from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from core.authorization import get_current_user
from core.database import get_db, get_redis
from main import app
from services import submission_list as service


def db(rows=None, total=0):
    conn, cur = MagicMock(), MagicMock()
    conn.autocommit, conn.commit, conn.rollback = AsyncMock(), AsyncMock(), AsyncMock()
    async def execute(sql, params):
        # Catch parameter-name/count mismatches against the MySQL driver boundary.
        assert sql.count("%s") == len(params)
    cur.execute = AsyncMock(side_effect=execute)
    cur.fetchone = AsyncMock(return_value={"total": total})
    cur.fetchall = AsyncMock(return_value=rows or [])
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)
    return conn


def actor(role="student", student_id=1):
    return SimpleNamespace(uuid="u", role=role, teachers_id=None, student_id=student_id)


async def test_empty_and_out_of_range_pages_keep_total_metadata(monkeypatch):
    conn = db(total=21)
    monkeypatch.setattr(service, "record_audit_log", AsyncMock())
    monkeypatch.setattr(service, "get_client_ip", lambda r: None)
    rows, metadata = await service.list_submissions(conn, actor(), 1, None, None, None, 3, 20, None)
    assert rows == [] and metadata.total_elements == 21 and metadata.total_pages == 2
    conn.commit.assert_awaited_once()


async def test_whitelist_and_number_serialization(monkeypatch):
    row = {"submission_id": 5, "student_id": 1, "student_name": "홍길동", "student_number": 2105,
           "area_name": "전문기술역량", "item_name": "자격증", "detail": "합격", "activity_date": None,
           "status": "인정완료", "status_code": 3, "approval_stage": "TEACHER_CONFIRMED", "granted_score": 50,
           "version": 2, "created_at": datetime(2026, 12, 1), "email": "hidden@example.invalid"}
    conn, audit = db([row], 1), AsyncMock()
    monkeypatch.setattr(service, "record_audit_log", audit)
    monkeypatch.setattr(service, "get_client_ip", lambda r: "127.0.0.1")
    rows, _ = await service.list_submissions(conn, actor(), 1, 2026, None, 3, 1, 20, None)
    result = rows[0].model_dump(mode="json")
    assert result["created_at"] == "2026-12-01T09:00:00+09:00"
    assert result["granted_score"] == 50 and "email" not in result
    assert audit.await_args.kwargs["ip_address"] == "127.0.0.1"


@pytest.mark.security
async def test_audit_failure_rolls_back_read(monkeypatch):
    conn = db()
    monkeypatch.setattr(service, "record_audit_log", AsyncMock(side_effect=RuntimeError("audit")))
    monkeypatch.setattr(service, "get_client_ip", lambda r: None)
    with pytest.raises(RuntimeError):
        await service.list_submissions(conn, actor(), 1, None, None, None, 1, 20, None)
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


@pytest.mark.security
async def test_student_cannot_select_other_student(monkeypatch, redis_wrapper):
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: actor())
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: MagicMock())
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)
    query = AsyncMock()
    monkeypatch.setattr("routers.submission_list.list_submissions", query)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        response = await c.get("/api/v2/submissions?student_id=2")
    assert response.status_code == 403
    query.assert_not_awaited()


@pytest.mark.security
async def test_student_id_is_bound_and_invalid_page_rejected(monkeypatch, redis_wrapper):
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: actor())
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: MagicMock())
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)
    from core.pagination import build_page_metadata
    query = AsyncMock(return_value=([], build_page_metadata(1, 20, 0)))
    monkeypatch.setattr("routers.submission_list.list_submissions", query)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        response = await c.get("/api/v2/submissions")
        invalid = await c.get("/api/v2/submissions?size=101")
    assert response.status_code == 200 and query.await_args.args[2] == 1
    assert invalid.status_code == 400


async def test_student_view_disables_direct_grant_scope_and_maps_item_ids(monkeypatch):
    row = {
        "submission_id": 5, "student_id": 1, "item_id": 7, "area_id": 3,
        "item_name": "자격증", "area_name": "전문기술역량", "status": "인정완료",
        "status_code": 3, "approval_stage": "TEACHER_CONFIRMED", "granted_score": 50,
        "version": 2, "created_at": datetime(2026, 12, 1),
    }
    conn = db([row], 1)
    monkeypatch.setattr(service, "record_audit_log", AsyncMock())
    rows, metadata = await service.list_submissions(
        conn, actor(role="teacher"), 1, 2026, None, None, 1, 20, None, student_view=True,
    )
    calls = conn.cursor.return_value.__aenter__.return_value.execute.await_args_list
    assert calls[0].args[1][-2] is False and calls[1].args[1][-4] is False
    assert metadata.total_elements == 1
    assert (rows[0].item_id, rows[0].area_id, rows[0].score) == (7, 3, 50)
    assert rows[0].model_dump(mode="json")["created_at"] == "2026-12-01T09:00:00+09:00"


async def test_both_list_queries_filter_account_and_retention(monkeypatch):
    conn = db()
    monkeypatch.setattr(service, "record_audit_log", AsyncMock())
    monkeypatch.setattr(service, "get_client_ip", lambda r: None)
    await service.list_submissions(conn, actor(role="admin"), None, None, None, None, 1, 20, None)
    calls = conn.cursor.return_value.__aenter__.return_value.execute.await_args_list
    for call in calls:
        sql, params = call.args
        assert "JOIN users u ON u.uuid=st.uuid" in sql
        assert "u.is_deleted=FALSE" in sql
        assert "st.retention_until >= %s" in sql
        assert params[1] == datetime.now(service.KST).date()
