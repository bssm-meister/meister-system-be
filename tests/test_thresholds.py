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
from schemas.thresholds import ThresholdBatch
from services.thresholds import save_thresholds, transaction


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
    assert (await client.delete("/api/v2/criteria/grade-thresholds/1?year=2026&grade=1")).status_code == 403
    assert (await client.put("/api/v2/criteria/grade-thresholds", json={})).status_code == 403


def test_threshold_formats():
    rows = [{"area_id": 1, "grade_level": k, "min_score": v} for k, v in zip("SAB", [90, 80, 70])]
    data = {"area_id": 1, "grade": 2, "s_threshold_pct": 90, "a_threshold_pct": 80, "b_threshold_pct": 70}
    assert (
        ThresholdBatch(year=2026, grade=2, thresholds=rows).grouped()
        == ThresholdBatch(year=2026, thresholds=[data]).grouped()
    )
    for bad in (
        rows[:2],
        rows + rows,
        [data, data],
        [dict(data, a_threshold_pct=91)],
        [dict(data, role="admin")],
        [dict(data, b_threshold_pct=-1)],
        [dict(data, grade=3)],
        [dict(data, s_threshold_pct=100.01)],
    ):
        with pytest.raises(ValidationError):
            ThresholdBatch(year=2026, grade=2, thresholds=bad)


def test_mutation_response_schemas():
    paths = app.openapi()["paths"]
    for path, method in [
        ("/api/v2/criteria/grade-thresholds", "put"),
        ("/api/v2/criteria/grade-thresholds/{area_id}", "delete"),
    ]:
        assert paths[path][method]["responses"]["200"]["content"]["application/json"]["schema"]


@pytest.mark.security
async def test_threshold_rate_limit_failure_is_closed(client, monkeypatch):
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: SimpleNamespace(role="admin", uuid="test"))
    check = AsyncMock(side_effect=RedisUnavailableError())
    monkeypatch.setattr("routers.thresholds.check_rate_limit", check)
    response = await client.get("/api/v2/criteria/grade-thresholds")
    assert response.status_code == 503
    check.assert_awaited_once()


@pytest.mark.security
async def test_audit_contains_actor_ip_and_details_and_rolls_back_on_failure(monkeypatch):
    conn = MagicMock()
    conn.autocommit, conn.commit, conn.rollback = AsyncMock(), AsyncMock(), AsyncMock()
    actor = SimpleNamespace(uuid="user", id="login", name="관리자", role="admin")
    audit = AsyncMock(side_effect=RuntimeError("audit unavailable"))
    monkeypatch.setattr("services.thresholds.record_audit_log", audit)
    with pytest.raises(RuntimeError):
        async with transaction(conn, actor, "SET_THRESHOLDS", 2026, "127.0.0.1", {"year": 2026}):
            pass
    assert audit.await_args.kwargs["actor"] is actor
    assert audit.await_args.kwargs["target_id"] == 2026
    assert audit.await_args.kwargs["ip_address"] == "127.0.0.1"
    assert audit.await_args.kwargs["details"] == {"year": 2026}
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


@pytest.mark.security
async def test_cancelled_transaction_closes_unusable_connection():
    conn = MagicMock()
    conn.autocommit = AsyncMock(side_effect=[None, RuntimeError("closed")])
    conn.rollback = AsyncMock(side_effect=RuntimeError("closed"))
    with pytest.raises(asyncio.CancelledError):
        async with transaction(conn, None, "SET_THRESHOLDS", 2026, "127.0.0.1", {}):
            raise asyncio.CancelledError()
    assert conn.close.call_count >= 1


@pytest.mark.security
async def test_threshold_audit_captures_previous_and_new_values(monkeypatch):
    conn = MagicMock()
    conn.autocommit, conn.commit, conn.rollback = AsyncMock(), AsyncMock(), AsyncMock()
    cur = MagicMock()
    cur.execute = AsyncMock()
    previous = {"s_threshold_pct": 90, "a_threshold_pct": 80, "b_threshold_pct": 70}
    cur.fetchone = AsyncMock(side_effect=[{"year_id": 1, "status": "ACTIVE"}, previous])
    cur.fetchall = AsyncMock(return_value=[{"area_id": 1, "grade": 0}])
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)
    audit = AsyncMock()
    monkeypatch.setattr("services.thresholds.record_audit_log", audit)
    body = ThresholdBatch(
        year=2026,
        thresholds=[{"area_id": 1, "grade": 2, "s_threshold_pct": 95, "a_threshold_pct": 85, "b_threshold_pct": 70}],
    )
    await save_thresholds(conn, SimpleNamespace(uuid="user", role="admin"), body, "127.0.0.1")
    record = audit.await_args.kwargs["details"]["areas"][0]
    assert record["previous"] == previous
    assert record["A"] == "85"
    conn.commit.assert_awaited_once()
