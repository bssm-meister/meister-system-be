from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from core.authorization import get_current_user
from core.database import get_db, get_redis
from core.exceptions import AppException, ErrorCode
from main import app
from services import years


def _make_conn(fetchone_seq, *, rowcount=1):
    cur = MagicMock()
    cur.execute = AsyncMock()
    cur.fetchone = AsyncMock(side_effect=fetchone_seq)
    cur.rowcount = rowcount

    @asynccontextmanager
    async def cursor_ctx(**_kwargs):
        yield cur

    conn = MagicMock()
    conn.cursor = cursor_ctx
    conn.autocommit = AsyncMock()
    conn.commit = AsyncMock()
    conn.rollback = AsyncMock()
    return conn, cur


@pytest.fixture
async def client(monkeypatch, redis_wrapper):
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: MagicMock())
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest.mark.security
@pytest.mark.parametrize("role", ["student", "teacher"])
async def test_delete_year_admin_only(client, monkeypatch, role):
    actor = SimpleNamespace(role=role, uuid="test")
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: actor)
    assert (await client.delete("/api/v2/years/2027")).status_code == 403


async def test_delete_year_not_found(monkeypatch):
    conn, _ = _make_conn([None])
    audit = AsyncMock()
    monkeypatch.setattr(years, "record_audit_log", audit)
    with pytest.raises(AppException) as exc:
        await years.delete_year(conn, SimpleNamespace(role="admin", uuid="a1"), 2090, "127.0.0.1")
    assert exc.value.error_code == ErrorCode.NOT_FOUND
    conn.rollback.assert_awaited_once()
    audit.assert_not_awaited()


async def test_delete_year_rejects_active(monkeypatch):
    conn, _ = _make_conn([{"year_id": 1, "status": "ACTIVE", "is_activated": 1}])
    audit = AsyncMock()
    monkeypatch.setattr(years, "record_audit_log", audit)
    with pytest.raises(AppException) as exc:
        await years.delete_year(conn, SimpleNamespace(role="admin", uuid="a1"), 2026, "127.0.0.1")
    assert exc.value.error_code == ErrorCode.CONFLICT
    conn.rollback.assert_awaited_once()
    audit.assert_not_awaited()


async def test_delete_year_rejects_confirmed_promotion(monkeypatch):
    conn, _ = _make_conn([
        {"year_id": 2, "status": "GRACE_PERIOD", "is_activated": 0},
        {"batch_id": 9},
    ])
    monkeypatch.setattr(years, "record_audit_log", AsyncMock())
    with pytest.raises(AppException) as exc:
        await years.delete_year(conn, SimpleNamespace(role="admin", uuid="a1"), 2027, "127.0.0.1")
    assert exc.value.error_code == ErrorCode.CONFLICT
    conn.rollback.assert_awaited_once()


@pytest.mark.parametrize("blocker_idx", [0, 1, 10])
async def test_delete_year_rejects_operational_data(monkeypatch, blocker_idx):
    # year row + promotion check (None) + blocker rows up to blocker_idx
    seq = [{"year_id": 2, "status": "GRACE_PERIOD", "is_activated": 0}, None]
    seq += [None] * blocker_idx
    seq.append({"1": 1})
    conn, _ = _make_conn(seq)
    monkeypatch.setattr(years, "record_audit_log", AsyncMock())
    with pytest.raises(AppException) as exc:
        await years.delete_year(conn, SimpleNamespace(role="admin", uuid="a1"), 2027, "127.0.0.1")
    assert exc.value.error_code == ErrorCode.CONFLICT
    conn.rollback.assert_awaited_once()


async def test_delete_cloned_preview_year_succeeds(monkeypatch):
    seq = [{"year_id": 2, "status": "GRACE_PERIOD", "is_activated": 0}, None] + [None] * len(years._DELETE_BLOCKERS)
    conn, cur = _make_conn(seq, rowcount=1)
    audit = AsyncMock()
    monkeypatch.setattr(years, "record_audit_log", audit)
    result = await years.delete_year(conn, SimpleNamespace(role="admin", uuid="a1"), 2027, "127.0.0.1")
    assert result["year"] == 2027
    assert result["deleted"] is True
    assert result["deleted_at"]
    executed_sql = [call.args[0] for call in cur.execute.await_args_list]
    assert any("DELETE FROM promotion_batches" in sql for sql in executed_sql)
    assert any("DELETE sr FROM scoring_rules" in sql for sql in executed_sql)
    assert any("DELETE i FROM evaluation_items" in sql for sql in executed_sql)
    assert any("DELETE FROM certification_areas" in sql for sql in executed_sql)
    assert any("DELETE FROM academic_years" in sql for sql in executed_sql)
    conn.commit.assert_awaited_once()
    audit.assert_awaited_once()


def test_year_delete_openapi_schema():
    op = app.openapi()["paths"]["/api/v2/years/{year}"]["delete"]
    assert op["responses"]["200"]["content"]["application/json"]["schema"]
