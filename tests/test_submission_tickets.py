from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from core.authorization import get_current_user
from core.database import get_db, get_redis
from core.exceptions import AppException
from main import app
from services import submission_tickets as service


def db(path="/uploads/submissions/test file.pdf"):
    conn, cur = MagicMock(), MagicMock()
    conn.autocommit, conn.commit, conn.rollback = AsyncMock(), AsyncMock(), AsyncMock()
    cur.execute = AsyncMock()
    cur.fetchone = AsyncMock(return_value={"file_path": path})
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)
    return conn


@pytest.mark.security
async def test_ticket_reuses_atomic_consumer_and_bound_path(monkeypatch, redis_wrapper, tmp_path):
    from core.security import consume_download_ticket

    conn = db()
    actor = SimpleNamespace(uuid="u", id="student-id", role="student", jti="jti-123", iat=1234.0)
    audit = AsyncMock()
    monkeypatch.setattr(service, "record_audit_log", audit)
    monkeypatch.setattr(service, "validate_file_path_under_root", lambda p: tmp_path / p)
    monkeypatch.setattr(service, "get_client_ip", lambda r: "127.0.0.1")
    result = await service.issue_submission_ticket(conn, redis_wrapper, actor, 5, None)
    assert result.expires_in == 60 and "/api/v2/uploads/submissions/test%20file.pdf" in result.download_url
    assert audit.await_args.kwargs["target_id"] == 5
    ticket = await consume_download_ticket(redis_wrapper, result.ticket, "submissions/test file.pdf")
    assert ticket["uuid"] == "u"
    assert ticket["actor_id"] == "student-id"
    assert ticket["jti"] == "jti-123"
    assert ticket["iat"] == 1234.0
    with pytest.raises(AppException):
        await consume_download_ticket(redis_wrapper, result.ticket, "submissions/test file.pdf")


@pytest.mark.security
@pytest.mark.parametrize("failure", ["audit", "file"])
async def test_failure_never_issues_ticket(monkeypatch, failure, tmp_path):
    conn = db(None if failure == "file" else "submissions/test.pdf")
    audit = AsyncMock(side_effect=RuntimeError("audit") if failure == "audit" else None)
    ticket = AsyncMock()
    monkeypatch.setattr(service, "record_audit_log", audit)
    monkeypatch.setattr(service, "validate_file_path_under_root", lambda p: tmp_path / p)
    monkeypatch.setattr(service, "get_client_ip", lambda r: None)
    monkeypatch.setattr(service, "create_download_ticket", ticket)
    with pytest.raises((AppException, RuntimeError)):
        await service.issue_submission_ticket(conn, MagicMock(), SimpleNamespace(uuid="u", role="student"), 5, None)
    ticket.assert_not_awaited()
    conn.commit.assert_not_awaited()


@pytest.mark.security
async def test_unowned_submission_is_denied_by_core(monkeypatch, redis_wrapper):
    conn = db()
    cur = conn.cursor.return_value.__aenter__.return_value
    cur.fetchone = AsyncMock(return_value={"student_id": 2, "status_code": 1})
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: conn)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)
    actor = SimpleNamespace(uuid="u", role="student", student_id=1)
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: actor)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        response = await c.post("/api/v2/submissions/5/download-ticket")
    assert response.status_code == 403


@pytest.mark.security
async def test_ticket_query_checks_account_and_retention_under_lock(monkeypatch, tmp_path):
    conn = db()
    monkeypatch.setattr(service, "record_audit_log", AsyncMock())
    monkeypatch.setattr(service, "validate_file_path_under_root", lambda p: tmp_path / p)
    monkeypatch.setattr(service, "get_client_ip", lambda r: None)
    monkeypatch.setattr(service, "create_download_ticket", AsyncMock(return_value="ticket"))
    actor = SimpleNamespace(uuid="u", id="student-id", role="student", jti="jti", iat=1.0)
    await service.issue_submission_ticket(conn, MagicMock(), actor, 5, None)
    sql, params = conn.cursor.return_value.__aenter__.return_value.execute.await_args.args
    assert "JOIN users u ON u.uuid=st.uuid" in sql
    assert "u.is_deleted=FALSE" in sql and "st.retention_until >= %s" in sql
    assert "FOR SHARE" in sql and sql.count("%s") == len(params)
