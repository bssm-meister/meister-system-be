from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from pydantic import ValidationError

from core.authorization import get_current_user
from core.database import get_db, get_redis
from core.exceptions import AppException, ErrorCode
from main import app
from schemas.submission_rejection import SubmissionRejection
from services import submission_rejection as service


def db(status=1, closed=False):
    conn, cur = MagicMock(), MagicMock(rowcount=1)
    conn.autocommit, conn.commit, conn.rollback = AsyncMock(), AsyncMock(), AsyncMock()
    cur.execute = AsyncMock()
    row = {"student_id": 1, "status_code": status, "granted_score": 0, "version": 1,
           "activity_date": date(2026,4,1), "activity_grade": 3, "scope_grade": 3, "scope_class": 1,
           "data_source": "STUDENT_SUBMISSION", "approval_stage": "SUBMITTED"}
    cur.fetchone = AsyncMock(side_effect=[{"year_id": 1}, {"status": "GRACE_PERIOD"},
        {"position": "정담임", "grade": 3, "class_no": 1}, row, {"is_closed": closed}])
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)
    return conn, cur


@pytest.mark.parametrize("target", [4,5])
async def test_reject_and_resubmission_request_update_stage_and_version(monkeypatch, target):
    conn, cur = db()
    audit = AsyncMock()
    monkeypatch.setattr(service, "record_audit_log", audit)
    result = await service.reject_submission(conn, SimpleNamespace(uuid="u", role="teacher", teachers_id=7),5,
        SubmissionRejection(status_code=target, comment="보완 요청", version=1),None)
    assert result.status_code==target and result.approval_stage=="REJECTED" and result.version==2
    update = next(call for call in cur.execute.await_args_list if "UPDATE submissions" in call.args[0])
    assert update.args[1][:3] == (target,"보완 요청",7)
    assert audit.await_args.kwargs["details"]["status_code"]==target
    conn.commit.assert_awaited_once()


@pytest.mark.security
@pytest.mark.parametrize("status", [3,4,5,6,7,8])
async def test_cannot_reject_after_review_is_complete(status):
    conn, cur = db(status=status)
    with pytest.raises(AppException):
        await service.reject_submission(conn, SimpleNamespace(uuid="u",role="teacher",teachers_id=7),5,
            SubmissionRejection(status_code=4,comment="검토",version=1),None)
    assert not any("UPDATE submissions" in call.args[0] for call in cur.execute.await_args_list)
    conn.commit.assert_not_awaited()


@pytest.mark.security
async def test_audit_failure_rolls_back(monkeypatch):
    conn, _ = db()
    monkeypatch.setattr(service,"record_audit_log",AsyncMock(side_effect=RuntimeError("audit failed")))
    with pytest.raises(RuntimeError):
        await service.reject_submission(conn,SimpleNamespace(uuid="u",role="teacher",teachers_id=7),5,
            SubmissionRejection(status_code=4,comment="검토",version=1),None)
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


@pytest.mark.security
@pytest.mark.parametrize("role", ["student","admin"])
async def test_non_evaluators_are_denied_before_database(monkeypatch,redis_wrapper,role):
    monkeypatch.setitem(app.dependency_overrides,get_current_user,lambda:SimpleNamespace(uuid="u",role=role))
    monkeypatch.setitem(app.dependency_overrides,get_db,lambda:MagicMock())
    monkeypatch.setitem(app.dependency_overrides,get_redis,lambda:redis_wrapper)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test") as c:
        result=await c.patch("/api/v2/submissions/5/reject",json={"status_code":4,"comment":"검토","version":1})
    assert result.status_code==403 and result.json()["code"]=="FORBIDDEN_EVALUATOR"


@pytest.mark.parametrize("status",[1,2,3,6,7,8])
def test_only_rejection_targets_are_accepted(status):
    with pytest.raises(ValidationError):
        SubmissionRejection(status_code=status,comment="검토",version=1)


@pytest.fixture(autouse=True)
def stub_reauthorization(monkeypatch):
    monkeypatch.setattr(service, "authorize_submission_access", AsyncMock())


@pytest.mark.security
async def test_revoked_permission_rolls_back_without_updating(monkeypatch):
    conn, cur = db()
    authorization = AsyncMock(side_effect=AppException(ErrorCode.FORBIDDEN))
    monkeypatch.setattr(service, "authorize_submission_access", authorization)
    with pytest.raises(AppException):
        await service.reject_submission(conn, SimpleNamespace(uuid='u', role='teacher', teachers_id=7), 5, SubmissionRejection(status_code=4, comment='검토', version=1), None)
    authorization.assert_awaited_once()
    assert any("FOR UPDATE" in call.args[0] for call in cur.execute.await_args_list)
    assert not any("UPDATE submissions" in call.args[0] for call in cur.execute.await_args_list)
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


@pytest.mark.security
async def test_changed_assignment_is_used_instead_of_cached_actor(monkeypatch):
    conn, cur = db()
    cur.fetchone.side_effect = [
        {"year_id": 1}, {"status": "GRACE_PERIOD"},
        {"position": "정담임", "grade": 3, "class_no": 2},
        {"student_id": 1, "scope_grade": 3, "scope_class": 1},
    ]
    actor = SimpleNamespace(uuid="u", role="teacher", teachers_id=7, year_id=1,
                            position="정담임", grade=3, class_no=1)
    auth = AsyncMock()
    monkeypatch.setattr(service, "authorize_submission_access", auth)
    with pytest.raises(AppException) as error:
        await service.reject_submission(conn, actor, 5,
            SubmissionRejection(status_code=4, comment="검토", version=1), None)
    assert error.value.error_code == ErrorCode.FORBIDDEN_CLASS_ACCESS
    assert auth.await_args.args[0].class_no == 2
    assert actor.class_no == 1
    assert any("teacher_yearly_assignments" in call.args[0] and "FOR SHARE" in call.args[0]
               for call in cur.execute.await_args_list)
    assert not any("UPDATE submissions" in call.args[0] for call in cur.execute.await_args_list)
    conn.rollback.assert_awaited_once()


@pytest.mark.security
async def test_revoked_teacher_assignment_is_rejected_before_submission_lock():
    conn, cur = db()
    cur.fetchone.side_effect = [{"year_id": 1}, {"status": "GRACE_PERIOD"},
                                {"position": None, "grade": None, "class_no": None}]
    actor = SimpleNamespace(uuid="u", role="teacher", teachers_id=7, year_id=1,
                            position="정담임", grade=3, class_no=1)
    with pytest.raises(AppException) as error:
        await service.reject_submission(conn, actor, 5,
            SubmissionRejection(status_code=4, comment="검토", version=1), None)
    assert error.value.error_code == ErrorCode.FORBIDDEN_EVALUATOR
    assert not any("FROM submissions s JOIN students" in call.args[0] for call in cur.execute.await_args_list)
    conn.rollback.assert_awaited_once()


@pytest.mark.security
async def test_locked_submission_query_checks_student_account_and_retention(monkeypatch):
    conn, cur = db()
    monkeypatch.setattr(service, "record_audit_log", AsyncMock())
    actor = SimpleNamespace(uuid="u", role="teacher", teachers_id=7)
    await service.reject_submission(conn, actor, 5, SubmissionRejection(status_code=4, comment='검토', version=1), None)
    sql, params = next(call.args for call in cur.execute.await_args_list
                       if "FROM submissions s JOIN students" in call.args[0])
    assert "JOIN users u ON u.uuid=st.uuid" in sql
    assert "u.is_deleted=FALSE" in sql and "st.retention_until >= %s" in sql
    assert "FOR UPDATE" in sql and sql.count("%s") == len(params)
