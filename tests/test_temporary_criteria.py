from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from pydantic import ValidationError

from core.authorization import get_current_user
from core.database import get_db, get_redis
from core.exceptions import AppException, RedisUnavailableError
from main import app
from schemas.temporary_criteria import TemporaryItemCreate
from services.temporary_criteria import create_temporary_item


def connection(area_score=90, status="ACTIVE"):
    conn, cur = MagicMock(), MagicMock(lastrowid=42)
    conn.autocommit, conn.commit, conn.rollback = AsyncMock(), AsyncMock(), AsyncMock()
    cur.execute = AsyncMock()
    cur.fetchone = AsyncMock(side_effect=[
        {"year": 2026}, {"year_id": 1, "status": status, "is_activated": True},
        {"area_id": 2, "grade": 0, "max_score": Decimal(str(area_score))},
    ])
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)
    return conn, cur


async def test_creation_sets_owner_flags_and_records_audit(monkeypatch):
    conn, cur = connection()
    audit = AsyncMock()
    monkeypatch.setattr("services.years.record_audit_log", audit)
    actor = SimpleNamespace(role="teacher", teachers_id=7)
    body = TemporaryItemCreate(area_id=2, name="특별 활동", max_score=20)
    result = await create_temporary_item(conn, actor, body, "127.0.0.1")
    assert result.item_id == 42 and result.is_temporary and not result.is_consumed
    assert result.created_by_teacher_id == 7
    assert cur.execute.await_args.args[1][-1] == 7
    assert audit.await_args.kwargs["target_type"] == "evaluation_items"
    assert audit.await_args.kwargs["target_id"] == 42
    assert audit.await_args.kwargs["details"]["item_id"] == 42
    assert audit.await_args.kwargs["ip_address"] == "127.0.0.1"
    conn.commit.assert_awaited_once()


@pytest.mark.security
@pytest.mark.parametrize("status,score", [("CLOSED", 90), ("GRACE_PERIOD", 90), ("ACTIVE", 10)])
async def test_invalid_year_or_cap_rolls_back(status, score, monkeypatch):
    conn, cur = connection(score, status)
    audit = AsyncMock()
    monkeypatch.setattr("services.years.record_audit_log", audit)
    with pytest.raises(AppException):
        await create_temporary_item(conn, SimpleNamespace(role="teacher", teachers_id=7),
                                    TemporaryItemCreate(area_id=2, name="활동", max_score=20), None)
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()
    assert not any("INSERT INTO" in c.args[0] for c in cur.execute.await_args_list)


@pytest.mark.security
async def test_audit_failure_rolls_back_created_item(monkeypatch):
    conn, _ = connection()
    monkeypatch.setattr("services.years.record_audit_log", AsyncMock(side_effect=RuntimeError("audit failed")))
    with pytest.raises(RuntimeError):
        await create_temporary_item(conn, SimpleNamespace(role="teacher", teachers_id=7),
                                    TemporaryItemCreate(area_id=2, name="활동", max_score=20), None)
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


@pytest.mark.security
@pytest.mark.parametrize("extra", [{"created_by_teacher_id": 1}, {"is_consumed": True}, {"role": "admin"}])
def test_server_fields_cannot_be_injected(extra):
    with pytest.raises(ValidationError):
        TemporaryItemCreate(area_id=2, name="활동", max_score=20, **extra)


@pytest.mark.security
@pytest.mark.parametrize("role", ["student", "admin"])
async def test_route_is_teacher_only(monkeypatch, redis_wrapper, role):
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: SimpleNamespace(role=role, uuid="u"))
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: MagicMock())
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/v2/criteria/items/temporary", json={"area_id": 2, "name": "활동", "max_score": 20})
    assert response.status_code == 403


@pytest.mark.security
async def test_redis_failure_does_not_create_item(monkeypatch, redis_wrapper):
    actor = SimpleNamespace(role="teacher", uuid="u", teachers_id=7)
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: actor)
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: MagicMock())
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)
    create = AsyncMock()
    monkeypatch.setattr("routers.temporary_criteria.create_temporary_item", create)
    monkeypatch.setattr("routers.temporary_criteria.check_rate_limit", AsyncMock(side_effect=RedisUnavailableError()))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/v2/criteria/items/temporary", json={"area_id": 2, "name": "활동", "max_score": 20})
    assert response.status_code == 503
    create.assert_not_awaited()


async def test_year_and_area_are_shared_locks(monkeypatch):
    conn, cur = connection()
    monkeypatch.setattr("services.years.record_audit_log", AsyncMock())
    await create_temporary_item(conn, SimpleNamespace(role="teacher", teachers_id=7),
        TemporaryItemCreate(area_id=2, name="활동", max_score=20), None)
    sqls = [call.args[0] for call in cur.execute.await_args_list]
    assert any("academic_years" in sql and "FOR SHARE" in sql for sql in sqls)
    assert any("certification_areas" in sql and "FOR SHARE" in sql for sql in sqls)
    assert not any("FOR UPDATE" in sql for sql in sqls)
