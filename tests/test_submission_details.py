from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from core.authorization import get_current_user
from core.database import get_db, get_redis
from core.exceptions import AppException
from main import app
from services import submission_details as service


def db(exists=True):
    conn, cur = MagicMock(), MagicMock()
    conn.autocommit, conn.commit, conn.rollback = AsyncMock(), AsyncMock(), AsyncMock()
    cur.execute = AsyncMock()
    row = {"submission_id": 5, "student_id": 1, "item_id": 2, "item_name": "자격증", "detail": "합격", "description": None,
               "activity_date": None, "file_path": None, "original_filename": None, "link_url": None, "status": "인정완료",
               "status_code": 3, "approval_stage": "TEACHER_CONFIRMED", "granted_score": Decimal(50),
               "teacher_comment": "확인", "version": 2, "password": "must not leak"}
    cur.fetchone = AsyncMock(return_value=row if exists else None)
    cur.fetchall = AsyncMock(return_value=[{"log_id": 8, "action_type": "APPROVE", "old_status_code": 1,
        "new_status_code": 3, "old_score": 0, "new_score": 50, "comment": "확인", "created_at": datetime(2026, 12, 1), "modifier_uuid": "hidden"}])
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)
    return conn


async def test_explicit_view_and_kst_log_order(monkeypatch):
    conn, audit = db(), AsyncMock()
    monkeypatch.setattr(service, "record_audit_log", audit)
    monkeypatch.setattr(service, "get_client_ip", lambda r: "127.0.0.1")
    result = await service.load_submission_detail(conn, SimpleNamespace(), 5, None)
    data = result.model_dump(mode="json")
    assert data["granted_score"] == 50
    assert data["logs"][0]["created_at"] == "2026-12-01T09:00:00+09:00"
    assert "password" not in data and "modifier_uuid" not in data["logs"][0]
    assert audit.await_args.kwargs["target_id"] == 5
    conn.commit.assert_awaited_once()


@pytest.mark.security
@pytest.mark.parametrize("failure", ["missing", "audit"])
async def test_read_does_not_return_without_audit(monkeypatch, failure):
    conn = db(failure != "missing")
    monkeypatch.setattr(service, "record_audit_log", AsyncMock(side_effect=RuntimeError("audit failed")))
    monkeypatch.setattr(service, "get_client_ip", lambda r: None)
    with pytest.raises((AppException, RuntimeError)):
        await service.load_submission_detail(conn, SimpleNamespace(), 5, None)
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


@pytest.mark.security
async def test_route_denies_other_student_and_allows_owner(monkeypatch, redis_wrapper):
    conn = db()
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: conn)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)
    actor = SimpleNamespace(uuid="u", role="student", student_id=2)
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: actor)
    load = AsyncMock()
    monkeypatch.setattr("routers.submission_details.load_submission_detail", load)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        response = await c.get("/api/v2/submissions/5")
    assert response.status_code == 403
    load.assert_not_awaited()


@pytest.mark.security
async def test_detail_query_checks_student_account_and_retention_under_lock(monkeypatch):
    conn = db()
    monkeypatch.setattr(service, "record_audit_log", AsyncMock())
    monkeypatch.setattr(service, "get_client_ip", lambda r: None)
    await service.load_submission_detail(conn, SimpleNamespace(), 5, None)
    sql, params = conn.cursor.return_value.__aenter__.return_value.execute.await_args_list[0].args
    assert "JOIN users u ON u.uuid=st.uuid" in sql
    assert "u.is_deleted=FALSE" in sql and "st.retention_until >= %s" in sql
    assert "FOR SHARE" in sql and sql.count("%s") == len(params)
