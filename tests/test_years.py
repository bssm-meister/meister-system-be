import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from pydantic import ValidationError

from core.authorization import get_current_user
from core.database import get_db, get_redis
from core.exceptions import RedisUnavailableError
from main import app
from schemas.years import ChangeYear, NewYear
from services import years


@pytest.fixture
async def client(monkeypatch, redis_wrapper):
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: MagicMock())
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest.mark.security
@pytest.mark.parametrize("role", ["student", "teacher"])
async def test_admin_only(client, monkeypatch, role):
    actor = SimpleNamespace(role=role, uuid="test")
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: actor)
    assert (await client.post("/api/v2/years", json={"year": 2027})).status_code == 403
    assert (await client.patch("/api/v2/years/2027", json={"status": "ACTIVE"})).status_code == 403


@pytest.mark.security
async def test_year_validation(client, monkeypatch):
    assert (await client.get("/api/v2/years")).status_code == 401
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: SimpleNamespace(role="admin", uuid="test"))
    assert (await client.post("/api/v2/years", json={"year": 2027, "role": "admin"})).status_code == 400
    with pytest.raises(ValidationError):
        ChangeYear(status="ACTIVE", is_activated=False)
    assert (await client.post("/api/v2/years", json={"year": 9999})).status_code == 400


def test_year_patch_has_response_schema():
    operation = app.openapi()["paths"]["/api/v2/years/{year}"]["patch"]
    assert operation["responses"]["200"]["content"]["application/json"]["schema"]


@pytest.mark.security
async def test_year_rate_limit_failure_is_closed(client, monkeypatch):
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: SimpleNamespace(role="admin", uuid="test"))
    check = AsyncMock(side_effect=RedisUnavailableError())
    monkeypatch.setattr("routers.years.check_rate_limit", check)
    response = await client.get("/api/v2/years")
    assert response.status_code == 503
    check.assert_awaited_once()


@pytest.mark.security
async def test_failed_audit_rolls_back(monkeypatch):
    conn = MagicMock()
    conn.autocommit, conn.commit, conn.rollback = AsyncMock(), AsyncMock(), AsyncMock()
    audit = AsyncMock(side_effect=RuntimeError)
    monkeypatch.setattr(years, "record_audit_log", audit)
    with pytest.raises(RuntimeError):
        await years.create_year(conn, SimpleNamespace(role="admin", uuid="test"), NewYear(year=2027), "127.0.0.1")
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()
    conn.autocommit.assert_awaited_with(True)
    assert audit.await_args.kwargs["target_id"] == 2027
    assert audit.await_args.kwargs["ip_address"] == "127.0.0.1"
    assert audit.await_args.kwargs["details"] == {"year": 2027, "status": "GRACE_PERIOD"}


@pytest.mark.security
async def test_cancelled_transaction_closes_unusable_connection():
    conn = MagicMock()
    conn.autocommit = AsyncMock(side_effect=[None, RuntimeError("closed")])
    conn.rollback = AsyncMock(side_effect=RuntimeError("closed"))
    with pytest.raises(asyncio.CancelledError):
        async with years.transaction(conn, None, "CREATE_YEAR", 2027, "127.0.0.1", {}):
            raise asyncio.CancelledError()
    assert conn.close.call_count >= 1


@pytest.mark.security
@pytest.mark.parametrize("previous_active", [False, None])
async def test_change_audit_captures_previous_and_new_status(monkeypatch, previous_active):
    conn = MagicMock()
    conn.autocommit, conn.commit, conn.rollback = AsyncMock(), AsyncMock(), AsyncMock()
    cur = MagicMock()
    cur.execute = AsyncMock()
    cur.fetchone = AsyncMock(return_value={"year_id": 7, "status": "GRACE_PERIOD", "is_activated": previous_active})
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)
    audit = AsyncMock()
    monkeypatch.setattr(years, "record_audit_log", audit)
    monkeypatch.setattr(years, "ensure_ready", AsyncMock())
    await years.change_year(
        conn, SimpleNamespace(uuid="user", role="admin"), 2027, ChangeYear(status="ACTIVE"), "127.0.0.1"
    )
    assert audit.await_args.kwargs["details"]["previous"] == {"status": "GRACE_PERIOD", "is_activated": previous_active}
    assert audit.await_args.kwargs["details"]["status"] == "ACTIVE"
    conn.commit.assert_awaited_once()
