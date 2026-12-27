from unittest.mock import AsyncMock, MagicMock

import pytest
from starlette.requests import Request

from core.authorization import Actor
from core.exceptions import AppException, ErrorCode
from routers import teacher_monthly_close as route


def setup_db(closure=None):
    conn, cur = MagicMock(), MagicMock()
    conn.autocommit, conn.commit, conn.rollback = AsyncMock(), AsyncMock(), AsyncMock()
    cur.execute = AsyncMock()
    cur.fetchone = AsyncMock(side_effect=[{"year_id": 7, "status": "ACTIVE"}, closure])
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)
    return conn, cur


async def call(conn):
    actor = Actor(uuid="admin", id="admin", name="관리자", role="admin", role_code=2)
    req = Request({"type": "http", "headers": [], "client": ("127.0.0.1", 1234)})
    return await route.close_monthly_evaluation(route.MonthlyCloseRequest(year=2026, month=4), req, actor, conn, None)


@pytest.fixture(autouse=True)
def dependencies(monkeypatch):
    monkeypatch.setattr(route, "check_rate_limit", AsyncMock())
    monkeypatch.setattr(route, "record_audit_log", AsyncMock())


async def test_close_inserts_and_commits():
    conn, cur = setup_db()
    result = await call(conn)
    assert result.data.is_closed is True
    assert "FOR UPDATE" in cur.execute.await_args_list[0].args[0]
    assert "INSERT INTO monthly_evaluation_closures" in cur.execute.await_args_list[2].args[0]
    conn.commit.assert_awaited_once()


async def test_already_closed_rolls_back():
    conn, _ = setup_db({"closure_id": 1, "is_closed": True})
    with pytest.raises(AppException) as exc:
        await call(conn)
    assert exc.value.error_code == ErrorCode.EVALUATION_PERIOD_CLOSED
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


async def test_audit_failure_rolls_back(monkeypatch):
    conn, _ = setup_db()
    monkeypatch.setattr(route, "record_audit_log", AsyncMock(side_effect=RuntimeError("audit failure")))
    with pytest.raises(RuntimeError):
        await call(conn)
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


def test_request_rejects_extra_fields():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        route.MonthlyCloseRequest(year=2026, month=4, extra_field=True)
