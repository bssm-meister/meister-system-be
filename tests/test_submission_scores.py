from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from core.exceptions import AppException, ErrorCode
from schemas.submission_scores import SubmissionScoreUpdate
from services import submission_scores as service


def db(status=3, grantor=False):
    conn, cur = MagicMock(), MagicMock(rowcount=1)
    conn.autocommit, conn.commit, conn.rollback = AsyncMock(), AsyncMock(), AsyncMock()
    cur.execute = AsyncMock()
    row={"student_id":1,"status_code":status,"granted_score":40,"version":2,"activity_grade":2,
         "activity_date":None,"data_source":"STUDENT_SUBMISSION","registered_by_uuid":None,
         "reviewer_id":7,"approval_stage":"TEACHER_CONFIRMED","item_max_score":Decimal(50),"area_max_score":90}
    cur.fetchone=AsyncMock(side_effect=[{"year_id":1},{"status":"GRACE_PERIOD"},row,{"is_deleted":grantor}])
    conn.cursor.return_value.__aenter__=AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__=AsyncMock(return_value=False)
    return conn,cur


async def test_score_and_audit_have_before_after_values(monkeypatch):
    conn,cur=db()
    audit=AsyncMock()
    monkeypatch.setattr(service,"record_audit_log",audit)
    result=await service.update_submission_score(conn,SimpleNamespace(uuid="u",role="teacher"),5,
        SubmissionScoreUpdate(score=Decimal("37.50"),reason="정정",version=2),None)
    assert result.model_dump(mode="json")=={"submission_id":5,"old_score":40.0,"new_score":37.5,"version":3}
    assert audit.await_args.kwargs["action_type"]=="SCORE_MODIFY"
    assert audit.await_args.kwargs["details"]["new_score"]=="37.50"
    assert any("INSERT INTO submissions_logs" in call.args[0] for call in cur.execute.await_args_list)
    conn.commit.assert_awaited_once()


@pytest.mark.security
@pytest.mark.parametrize("retired",[False,True])
async def test_admin_handover_requires_retired_grantor(monkeypatch,retired):
    conn,_=db(grantor=retired)
    monkeypatch.setattr(service,"record_audit_log",AsyncMock())
    call=service.update_submission_score(conn,SimpleNamespace(uuid="a",role="admin"),5,
        SubmissionScoreUpdate(score=30,reason="이관",version=2),None)
    if retired:
        assert (await call).new_score==30
    else:
        with pytest.raises(AppException) as exc:
            await call
        assert exc.value.error_code==ErrorCode.FORBIDDEN
        conn.commit.assert_not_awaited()


@pytest.mark.security
async def test_score_above_item_cap_is_invalid():
    conn,_=db()
    with pytest.raises(AppException) as exc:
        await service.update_submission_score(conn,SimpleNamespace(uuid="u",role="teacher"),5,
            SubmissionScoreUpdate(score=51,reason="상한 초과",version=2),None)
    assert exc.value.error_code==ErrorCode.INVALID_SCORE
    conn.commit.assert_not_awaited()


@pytest.mark.security
@pytest.mark.parametrize("status",[1,2,4,5,6,7,8])
async def test_only_confirmed_scores_can_change(status):
    conn,_=db(status=status)
    with pytest.raises(AppException):
        await service.update_submission_score(conn,SimpleNamespace(uuid="u",role="teacher"),5,
            SubmissionScoreUpdate(score=30,reason="정정",version=2),None)
    conn.commit.assert_not_awaited()


@pytest.mark.security
async def test_audit_failure_rolls_back(monkeypatch):
    conn,_=db()
    monkeypatch.setattr(service,"record_audit_log",AsyncMock(side_effect=RuntimeError("audit failed")))
    with pytest.raises(RuntimeError):
        await service.update_submission_score(conn,SimpleNamespace(uuid="u",role="teacher"),5,
            SubmissionScoreUpdate(score=30,reason="정정",version=2),None)
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


@pytest.mark.parametrize("score",[-1,1000,1.001])
def test_invalid_precision_and_range(score):
    with pytest.raises(ValidationError):
        SubmissionScoreUpdate(score=score,reason="정정",version=2)
