from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from core.authorization import get_current_user
from core.database import get_db, get_redis
from core.exceptions import RedisUnavailableError
from main import app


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
    assert (await client.post("/api/v2/years/2027/copy-from/2026")).status_code == 403


async def test_copy_response(client, monkeypatch):
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: SimpleNamespace(role="admin", uuid="test"))
    copy = AsyncMock(
        return_value={
            "source_year": 2026,
            "target_year": 2027,
            "copied_areas_count": 5,
            "copied_items_count": 2,
            "copied_teacher_mappings_count": 0,
            "copied_thresholds_count": 20,
            "actor_uuid": "test",
        }
    )
    monkeypatch.setattr("routers.criteria_copy.copy_criteria_from_year", copy)
    data = (await client.post("/api/v2/years/2027/copy-from/2026")).json()["data"]
    assert data["copied_items_count"] == 2 and "actor_uuid" not in data
    assert copy.await_args.args[1:] == (2026, 2027, "test")


@pytest.mark.security
async def test_copy_rate_limit_failure_is_closed(client, monkeypatch):
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: SimpleNamespace(role="admin", uuid="test"))
    check = AsyncMock(side_effect=RedisUnavailableError())
    monkeypatch.setattr("routers.criteria_copy.check_rate_limit", check)
    response = await client.post("/api/v2/years/2027/copy-from/2026")
    assert response.status_code == 503
    check.assert_awaited_once()
