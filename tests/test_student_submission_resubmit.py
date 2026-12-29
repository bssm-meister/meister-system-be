from datetime import date
from unittest.mock import AsyncMock, MagicMock

import pytest
from starlette.requests import Request

from core.authorization import Actor
from core.exceptions import AppException, ErrorCode
from routers import student_submission_resubmit as route


def database(student_id=12):
    conn, cur = MagicMock(), MagicMock()
    conn.autocommit, conn.commit, conn.rollback = AsyncMock(), AsyncMock(), AsyncMock()
    cur.execute = AsyncMock()
    cur.rowcount = 1
    cur.fetchone = AsyncMock(side_effect=[
        {"year_id": 1}, {"status": "ACTIVE", "year": 2026},
        {"student_id": student_id, "status_code": 5, "approval_stage": "REJECTED",
         "data_source": "STUDENT_SUBMISSION", "version": 1, "granted_score": 0,
         "activity_date": date(2026, 4, 1), "grade": 2},
    ])
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)
    return conn, cur


async def run(conn):
    actor = Actor(uuid="student", id="student", name="학생", role="student", role_code=0, student_id=12)
    request = Request({"type": "http", "headers": [], "client": ("127.0.0.1", 1234)})
    return await route.resubmit(route.ResubmitRequest(version=1, content="보완"), request, 20, actor, conn, None)


@pytest.fixture(autouse=True)
def dependencies(monkeypatch):
    monkeypatch.setattr(route, "check_rate_limit", AsyncMock())
    monkeypatch.setattr(route, "record_audit_log", AsyncMock())


async def test_resubmission_increments_version():
    conn, _ = database()
    result = await run(conn)
    assert result.data.version == 2
    assert result.data.status_code == 1
    conn.commit.assert_awaited_once()


async def test_other_student_is_denied():
    conn, _ = database(student_id=13)
    with pytest.raises(AppException) as error:
        await run(conn)
    assert error.value.error_code == ErrorCode.FORBIDDEN
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


async def test_audit_failure_rolls_back(monkeypatch):
    conn, _ = database()
    monkeypatch.setattr(route, "record_audit_log", AsyncMock(side_effect=RuntimeError("audit failed")))
    with pytest.raises(RuntimeError):
        await run(conn)
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


async def test_uploaded_file_is_cleaned_up_if_audit_fails(monkeypatch):
    from io import BytesIO

    from starlette.datastructures import UploadFile

    conn, _ = database()
    saved = {"file_path": "/uploads/submissions/new.pdf", "original_filename": "new.pdf"}
    monkeypatch.setattr(route, "save_plan_attachment", AsyncMock(return_value=saved))
    cleanup = AsyncMock()
    monkeypatch.setattr(route, "discard_plan_attachment", cleanup)
    monkeypatch.setattr(route, "record_audit_log", AsyncMock(side_effect=RuntimeError("audit failed")))
    actor = Actor(uuid="student", id="student", name="학생", role="student", role_code=0, student_id=12)
    request = Request({"type": "http", "headers": [], "client": ("127.0.0.1", 1234)})
    with pytest.raises(RuntimeError):
        await route.resubmit(route.ResubmitRequest(version=1), request, 20, actor, conn, None,
                             uploaded_file=UploadFile(filename="new.pdf", file=BytesIO(b"PDF")))
    conn.rollback.assert_awaited_once()
    cleanup.assert_awaited_once()


async def test_uploaded_file_is_retained_after_commit(monkeypatch):
    from io import BytesIO

    from starlette.datastructures import UploadFile

    conn, cur = database()
    saved = {"file_path": "/uploads/submissions/new.pdf", "original_filename": "new.pdf"}
    monkeypatch.setattr(route, "save_plan_attachment", AsyncMock(return_value=saved))
    cleanup = AsyncMock()
    monkeypatch.setattr(route, "discard_plan_attachment", cleanup)
    actor = Actor(uuid="student", id="student", name="학생", role="student", role_code=0, student_id=12)
    request = Request({"type": "http", "headers": [], "client": ("127.0.0.1", 1234)})
    await route.resubmit(route.ResubmitRequest(version=1), request, 20, actor, conn, None,
                         uploaded_file=UploadFile(filename="new.pdf", file=BytesIO(b"PDF")))
    update_args = cur.execute.await_args_list[3].args[1]
    assert update_args[1] == saved["file_path"]
    assert update_args[3] == saved["original_filename"]
    conn.commit.assert_awaited_once()
    cleanup.assert_not_awaited()


async def test_activity_date_change_checks_both_months_and_updates_fields():
    conn, cur = database()
    cur.fetchone.side_effect = [
        {"year_id": 1}, {"status": "ACTIVE", "year": 2026},
        {"student_id": 12, "status_code": 5, "approval_stage": "REJECTED",
         "data_source": "STUDENT_SUBMISSION", "version": 1, "granted_score": 0,
         "activity_date": date(2026, 3, 1), "grade": 3},
        {"is_closed": False}, {"is_closed": False},
    ]
    actor = Actor(uuid="student", id="student", name="학생", role="student", role_code=0, student_id=12)
    request = Request({"type": "http", "headers": [], "client": ("127.0.0.1", 1234)})
    body = route.ResubmitRequest(version=1, detail=" 새 활동 ", activity_date=date(2026, 4, 1),
                                 link_url="https://example.com/evidence")
    await route.resubmit(body, request, 20, actor, conn, None)
    assert cur.execute.await_args_list[3].args[1] == (1, 3)
    assert cur.execute.await_args_list[4].args[1] == (1, 4)
    update = cur.execute.await_args_list[5].args[1]
    assert update[4:8] == ("새 활동", date(2026, 4, 1), 1, "https://example.com/evidence")


async def test_new_activity_month_cannot_be_closed():
    conn, cur = database()
    cur.fetchone.side_effect = [
        {"year_id": 1}, {"status": "ACTIVE", "year": 2026},
        {"student_id": 12, "status_code": 5, "approval_stage": "REJECTED",
         "data_source": "STUDENT_SUBMISSION", "version": 1, "granted_score": 0,
         "activity_date": date(2026, 3, 1), "grade": 3},
        {"is_closed": False}, {"is_closed": True},
    ]
    actor = Actor(uuid="student", id="student", name="학생", role="student", role_code=0, student_id=12)
    request = Request({"type": "http", "headers": [], "client": ("127.0.0.1", 1234)})
    with pytest.raises(AppException) as error:
        await route.resubmit(route.ResubmitRequest(version=1, activity_date=date(2026, 4, 1)),
                             request, 20, actor, conn, None)
    assert error.value.error_code == ErrorCode.EVALUATION_PERIOD_CLOSED
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


def test_unknown_request_field_is_rejected():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        route.ResubmitRequest(version=1, unknown_field="value")


async def test_other_file_category_is_rejected_before_ownership_lookup(monkeypatch):
    conn, _ = database()
    check = AsyncMock()
    monkeypatch.setattr(route, "authorize_file_ownership", check)
    actor = Actor(uuid="student", id="student", name="학생", role="student", role_code=0, student_id=12)
    request = Request({"type": "http", "headers": [], "client": ("127.0.0.1", 1234)})
    with pytest.raises(AppException) as error:
        await route.resubmit(route.ResubmitRequest(version=1, file_path="volunteer_records/example.pdf"),
                             request, 20, actor, conn, None)
    assert error.value.error_code == ErrorCode.FORBIDDEN
    check.assert_not_awaited()


async def test_rate_limit_runs_before_multipart_parse(monkeypatch):
    req = MagicMock()
    req.headers = {"content-type": "multipart/form-data"}
    limiter = AsyncMock(side_effect=AppException(ErrorCode.RATE_LIMIT_EXCEEDED))
    monkeypatch.setattr(route, "check_rate_limit", limiter)
    with pytest.raises(AppException):
        await route.resubmit_endpoint(req, 20, Actor(uuid="student", id="student", name="학생",
                                      role="student", role_code=0, student_id=12), object(), object())
    req.form.assert_not_called()


async def test_multipart_upload_is_closed_after_endpoint(monkeypatch):
    import httpx
    from fastapi import FastAPI

    from core.authorization import get_current_user
    from core.database import get_db, get_redis

    app = FastAPI()
    app.include_router(route.router, prefix="/api/v2")
    actor = Actor(uuid="student", id="student", name="학생", role="student", role_code=0, student_id=12)
    app.dependency_overrides[get_current_user] = lambda: actor
    app.dependency_overrides[get_db] = lambda: object()
    app.dependency_overrides[get_redis] = lambda: object()
    captured = {}

    async def fake_resubmit(body, request, submission_id, actor, conn, redis, *, uploaded_file=None):
        captured["file"] = uploaded_file
        assert not uploaded_file.file.closed
        return route.SrFormat.ok(data=route.ResubmitView(submission_id=submission_id, version=2,
                                 updated_at=route.datetime.now(route.KST)))

    monkeypatch.setattr(route, "resubmit", fake_resubmit)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/v2/submissions/20/resubmit", data={"version": "1"},
                                     files={"file": ("evidence.pdf", b"%PDF-1.4", "application/pdf")})
    assert response.status_code == 200
    assert captured["file"].file.closed


@pytest.mark.parametrize("year_status", ["ACTIVE", "GRACE_PERIOD"])
async def test_promoted_record_is_allowed_only_in_grace_period(year_status):
    conn, cur = database()
    cur.fetchone.side_effect = [
        {"year_id": 1}, {"status": year_status, "year": 2026},
        {"student_id": 12, "status_code": 5, "approval_stage": "REJECTED",
         "data_source": "STUDENT_SUBMISSION", "version": 1, "granted_score": 0,
         "activity_date": date(2026, 4, 1), "grade": 2} if year_status == "GRACE_PERIOD" else None,
    ]
    async def enforce_promoted_predicate(sql, params):
        if "r.record_status" in sql:
            assert "r.record_status='PROMOTED' AND %s='GRACE_PERIOD'" in sql
            assert params[2] == year_status
    cur.execute.side_effect = enforce_promoted_predicate
    if year_status == "GRACE_PERIOD":
        result = await run(conn)
        assert result.data.version == 2
        conn.commit.assert_awaited_once()
    else:
        with pytest.raises(AppException) as error:
            await run(conn)
        assert error.value.error_code == ErrorCode.SUBMISSION_NOT_FOUND
        conn.rollback.assert_awaited_once()
