from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from pydantic import ValidationError

from core.authorization import get_current_user
from core.database import get_db, get_redis
from core.exceptions import AppException, ErrorCode
from main import app
from schemas.submission_appeals import SubmissionAppeal
from services import submission_appeals as service


def db(status=3, version=2, closed=False):
    conn, cur = MagicMock(), MagicMock(rowcount=1)
    conn.autocommit, conn.commit, conn.rollback = AsyncMock(), AsyncMock(), AsyncMock()
    cur.execute = AsyncMock()
    row = {"student_id": 1, "status_code": status, "granted_score": 40, "version": version,
           "activity_date": date(2026, 4, 1), "activity_grade": 3}
    cur.fetchone = AsyncMock(side_effect=[{"year_id": 1}, {"status": "GRACE_PERIOD"}, row,
        {"is_closed": closed}, {"version": 3, "appeal_submitted_at": datetime(2026, 12, 1)}])
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)
    return conn, cur


@pytest.mark.parametrize("status", [3, 4])
async def test_appeal_from_allowed_states_records_version_log_and_audit(monkeypatch, status):
    conn, cur = db(status=status)
    audit = AsyncMock()
    monkeypatch.setattr(service, "record_audit_log", audit)
    result = await service.submit_appeal(conn, SimpleNamespace(uuid="u", role="student", student_id=1), 5,
                                       SubmissionAppeal(appeal_reason="재검토 요청", version=2), None)
    assert result.status_code == 6 and result.version == 3
    assert result.appeal_submitted_at.isoformat() == "2026-12-01T09:00:00+09:00"
    assert any("INSERT INTO submissions_logs" in call.args[0] for call in cur.execute.await_args_list)
    assert audit.await_args.kwargs["details"]["previous_status"] == status
    conn.commit.assert_awaited_once()


@pytest.mark.security
@pytest.mark.parametrize("status", [1, 2, 5, 6, 7, 8])
async def test_disallowed_states_do_not_mutate(monkeypatch, status):
    conn, cur = db(status=status)
    with pytest.raises(AppException) as exc:
        await service.submit_appeal(conn, SimpleNamespace(uuid="u", role="student", student_id=1), 5,
                                   SubmissionAppeal(appeal_reason="재검토", version=2), None)
    assert exc.value.error_code == ErrorCode.CONFLICT
    assert not any("UPDATE submissions" in call.args[0] for call in cur.execute.await_args_list)
    conn.rollback.assert_awaited_once()


@pytest.mark.security
async def test_closed_month_cannot_be_changed():
    conn, _ = db(closed=True)
    with pytest.raises(AppException) as exc:
        await service.submit_appeal(conn, SimpleNamespace(uuid="u", role="student", student_id=1), 5,
                                   SubmissionAppeal(appeal_reason="재검토", version=2), None)
    assert exc.value.error_code == ErrorCode.EVALUATION_PERIOD_CLOSED
    conn.commit.assert_not_awaited()


@pytest.mark.security
async def test_audit_failure_rolls_back(monkeypatch):
    conn, _ = db()
    monkeypatch.setattr(service, "record_audit_log", AsyncMock(side_effect=RuntimeError("audit failed")))
    with pytest.raises(RuntimeError):
        await service.submit_appeal(conn, SimpleNamespace(uuid="u", role="student", student_id=1), 5,
                                   SubmissionAppeal(appeal_reason="재검토", version=2), None)
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


@pytest.mark.security
async def test_version_conflict_uses_core_checker(monkeypatch):
    conn, _ = db(version=3)
    check = AsyncMock(side_effect=AppException(ErrorCode.OPTIMISTIC_LOCK_CONFLICT))
    monkeypatch.setattr(service, "assert_optimistic_lock", check)
    with pytest.raises(AppException) as exc:
        await service.submit_appeal(conn, SimpleNamespace(uuid="u", role="student", student_id=1), 5,
                                   SubmissionAppeal(appeal_reason="재검토", version=2), None)
    assert exc.value.error_code == ErrorCode.OPTIMISTIC_LOCK_CONFLICT
    check.assert_awaited_once_with(conn, "submissions", "submission_id", 5, 2, 0)


@pytest.mark.security
@pytest.mark.parametrize("extra", [{"status_code": 3}, {"granted_score": 50}, {"student_id": 2}])
def test_server_fields_rejected(extra):
    with pytest.raises(ValidationError):
        SubmissionAppeal(appeal_reason="재검토", version=2, **extra)


@pytest.mark.security
@pytest.mark.parametrize("role", ["teacher", "admin"])
async def test_non_student_roles_are_denied(monkeypatch, redis_wrapper, role):
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: SimpleNamespace(uuid="u", role=role))
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: MagicMock())
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        response = await c.post("/api/v2/submissions/5/appeal", json={"appeal_reason": "재검토", "version": 2})
    assert response.status_code == 403


@pytest.mark.security
async def test_appeal_locks_student_account_and_checks_retention(monkeypatch):
    conn, cur = db()
    monkeypatch.setattr(service, "record_audit_log", AsyncMock())
    await service.submit_appeal(conn, SimpleNamespace(uuid="u", role="student", student_id=1), 5,
        SubmissionAppeal(appeal_reason="재검토", version=2), None)
    sql, params = next(call.args for call in cur.execute.await_args_list
                       if "FROM submissions s JOIN students" in call.args[0])
    assert "JOIN users u ON u.uuid=st.uuid" in sql
    assert "u.is_deleted=FALSE" in sql and "st.retention_until >= %s" in sql
    assert "FOR UPDATE" in sql and sql.count("%s") == len(params)
