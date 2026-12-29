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
         "reviewer_id":7,"scope_grade":2,"scope_class":1,"approval_stage":"TEACHER_CONFIRMED","item_max_score":Decimal(50),"area_max_score":90}
    async def fetch():
        sql = cur.execute.await_args.args[0]
        if "SELECT COALESCE(s.activity_year_id" in sql:
            return {"year_id": 1}
        if "SELECT status FROM academic_years" in sql:
            return {"status": "GRACE_PERIOD"}
        if "FROM teachers t JOIN users u" in sql:
            return {"position": "정담임", "grade": 2, "class_no": 1}
        if "SELECT s.student_id" in sql:
            return row
        if "AS is_deleted" in sql:
            return {"is_deleted": grantor}
        raise AssertionError(sql)
    cur.fetchone=AsyncMock(side_effect=fetch)
    conn.cursor.return_value.__aenter__=AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__=AsyncMock(return_value=False)
    return conn,cur


async def test_score_and_audit_have_before_after_values(monkeypatch):
    conn,cur=db()
    audit=AsyncMock()
    monkeypatch.setattr(service,"record_audit_log",audit)
    result=await service.update_submission_score(conn,SimpleNamespace(uuid="u",role="teacher",teachers_id=7),5,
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
        await service.update_submission_score(conn,SimpleNamespace(uuid="u",role="teacher",teachers_id=7),5,
            SubmissionScoreUpdate(score=51,reason="상한 초과",version=2),None)
    assert exc.value.error_code==ErrorCode.INVALID_SCORE
    conn.commit.assert_not_awaited()


@pytest.mark.security
@pytest.mark.parametrize("status",[1,2,4,5,6,7,8])
async def test_only_confirmed_scores_can_change(status):
    conn,_=db(status=status)
    with pytest.raises(AppException):
        await service.update_submission_score(conn,SimpleNamespace(uuid="u",role="teacher",teachers_id=7),5,
            SubmissionScoreUpdate(score=30,reason="정정",version=2),None)
    conn.commit.assert_not_awaited()


@pytest.mark.security
async def test_audit_failure_rolls_back(monkeypatch):
    conn,_=db()
    monkeypatch.setattr(service,"record_audit_log",AsyncMock(side_effect=RuntimeError("audit failed")))
    with pytest.raises(RuntimeError):
        await service.update_submission_score(conn,SimpleNamespace(uuid="u",role="teacher",teachers_id=7),5,
            SubmissionScoreUpdate(score=30,reason="정정",version=2),None)
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


@pytest.mark.parametrize("score",[-1,1000,1.001])
def test_invalid_precision_and_range(score):
    with pytest.raises(ValidationError):
        SubmissionScoreUpdate(score=score,reason="정정",version=2)


@pytest.fixture(autouse=True)
def stub_reauthorization(monkeypatch):
    monkeypatch.setattr(service, "authorize_submission_access", AsyncMock())


@pytest.mark.security
async def test_revoked_permission_rolls_back_without_updating(monkeypatch):
    conn, cur = db()
    authorization = AsyncMock(side_effect=AppException(ErrorCode.FORBIDDEN))
    monkeypatch.setattr(service, "authorize_submission_access", authorization)
    with pytest.raises(AppException):
        await service.update_submission_score(conn, SimpleNamespace(uuid='u', role='teacher', teachers_id=7), 5, SubmissionScoreUpdate(score=10, version=2, reason="정정"), None)
    authorization.assert_awaited_once()
    assert any("FOR UPDATE" in call.args[0] for call in cur.execute.await_args_list)
    assert not any("UPDATE submissions" in call.args[0] for call in cur.execute.await_args_list)
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


@pytest.mark.security
async def test_changed_assignment_blocks_non_grantor_teacher(monkeypatch):
    conn, cur = db()
    original_fetch = cur.fetchone.side_effect
    async def fetch_changed():
        row = await original_fetch()
        if "FROM teachers t JOIN users u" in cur.execute.await_args.args[0]:
            return {"position": "정담임", "grade": 2, "class_no": 2}
        if "SELECT s.student_id" in cur.execute.await_args.args[0]:
            return {**row, "reviewer_id": 9}
        return row
    cur.fetchone.side_effect = fetch_changed
    actor = SimpleNamespace(uuid="u", role="teacher", teachers_id=7, year_id=1,
                            position="정담임", grade=2, class_no=1)
    auth = AsyncMock()
    monkeypatch.setattr(service, "authorize_submission_access", auth)
    with pytest.raises(AppException) as error:
        await service.update_submission_score(conn, actor, 5,
            SubmissionScoreUpdate(score=10, reason="정정", version=2), None)
    assert error.value.error_code == ErrorCode.FORBIDDEN_CLASS_ACCESS
    assert auth.await_args.args[0].class_no == 2
    assert actor.class_no == 1
    assert any("teacher_yearly_assignments" in call.args[0] and "FOR SHARE" in call.args[0]
               for call in cur.execute.await_args_list)
    assert not any("UPDATE submissions" in call.args[0] for call in cur.execute.await_args_list)
    conn.rollback.assert_awaited_once()


@pytest.mark.security
async def test_original_reviewer_can_correct_without_homeroom_assignment(monkeypatch):
    conn, cur = db()
    original_fetch = cur.fetchone.side_effect
    async def fetch_without_assignment():
        row = await original_fetch()
        if "FROM teachers t JOIN users u" in cur.execute.await_args.args[0]:
            return {"position": None, "grade": None, "class_no": None}
        return row
    cur.fetchone.side_effect = fetch_without_assignment
    monkeypatch.setattr(service, "record_audit_log", AsyncMock())
    result = await service.update_submission_score(
        conn, SimpleNamespace(uuid="u", role="teacher", teachers_id=7), 5,
        SubmissionScoreUpdate(score=10, reason="정정", version=2), None,
    )
    assert result.new_score == 10
    conn.commit.assert_awaited_once()


@pytest.mark.security
async def test_deleted_teacher_cannot_correct_even_as_original_reviewer():
    conn, cur = db()
    original_fetch = cur.fetchone.side_effect
    async def fetch_deleted():
        if "FROM teachers t JOIN users u" in cur.execute.await_args.args[0]:
            return None
        return await original_fetch()
    cur.fetchone.side_effect = fetch_deleted
    with pytest.raises(AppException) as error:
        await service.update_submission_score(
            conn, SimpleNamespace(uuid="u", role="teacher", teachers_id=7), 5,
            SubmissionScoreUpdate(score=10, reason="정정", version=2), None,
        )
    assert error.value.error_code == ErrorCode.FORBIDDEN
    assert not any("UPDATE submissions" in call.args[0] for call in cur.execute.await_args_list)
    conn.rollback.assert_awaited_once()


@pytest.mark.security
async def test_locked_submission_query_checks_student_account_and_retention(monkeypatch):
    conn, cur = db()
    monkeypatch.setattr(service, "record_audit_log", AsyncMock())
    actor = SimpleNamespace(uuid="u", role="teacher", teachers_id=7)
    await service.update_submission_score(conn, actor, 5, SubmissionScoreUpdate(score=10, reason='정정', version=2), None)
    sql, params = next(call.args for call in cur.execute.await_args_list
                       if "FROM submissions s JOIN students" in call.args[0])
    assert "JOIN users u ON u.uuid=st.uuid" in sql
    assert "u.is_deleted=FALSE" in sql and "st.retention_until >= %s" in sql
    assert "FOR UPDATE" in sql and sql.count("%s") == len(params)
