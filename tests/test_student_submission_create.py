from datetime import date
from io import BytesIO
from unittest.mock import AsyncMock, MagicMock

import pytest
from starlette.datastructures import UploadFile
from starlette.requests import Request

from core.authorization import Actor
from core.exceptions import AppException, ErrorCode
from core.middleware import DEFAULT_MAX_BODY_BYTES, UPLOAD_MAX_BODY_BYTES, _resolve_body_limit
from routers import student_submission_create as route


def setup_database(record=True):
    conn, cur = MagicMock(), MagicMock()
    conn.autocommit, conn.commit, conn.rollback = AsyncMock(), AsyncMock(), AsyncMock()
    cur.execute = AsyncMock()
    cur.lastrowid = 55
    cur.fetchone = AsyncMock(side_effect=[
        {"year_id": 1, "year": 2026},
        {"grade": 2} if record else None,
        {"is_active": True, "is_temporary": False, "requires_evidence": True, "target_grade": 0, "area_grade": 0},
    ])
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)
    return conn, cur


def student():
    return Actor(uuid="student-id", id="student", name="학생", role="student", role_code=0, student_id=12)


async def submit(conn, actor, file=None):
    request = Request({"type": "http", "client": ("127.0.0.1", 12345), "headers": []})
    return await route.create_submission(request, 7, "자격증", date(2026, 4, 1),
                                         None, "https://example.com/cert", file, actor, conn, object())


@pytest.fixture(autouse=True)
def mock_rate_limit(monkeypatch):
    monkeypatch.setattr(route, "check_rate_limit", AsyncMock())


async def test_submit_links_own_student_and_records_audit(monkeypatch):
    conn, cur = setup_database()
    audit = AsyncMock()
    monkeypatch.setattr(route, "record_audit_log", audit)
    result = await submit(conn, student())
    assert result.data.submission_id == 55
    assert result.data.student_id == 12
    assert cur.execute.await_args_list[1].args[1] == (12, "student-id", 1)
    conn.commit.assert_awaited_once()
    audit.assert_awaited_once()


async def test_missing_student_record_rolls_back_without_submit(monkeypatch):
    conn, cur = setup_database(record=False)
    with pytest.raises(AppException) as error:
        await submit(conn, student())
    assert error.value.error_code == ErrorCode.FORBIDDEN
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()
    assert cur.execute.await_count == 2


async def test_audit_failure_rolls_back_and_deletes_file(monkeypatch):
    conn, _ = setup_database()
    saved = {"file_path": "/uploads/submissions/example.pdf", "original_filename": "example.pdf"}
    monkeypatch.setattr(route, "save_plan_attachment", AsyncMock(return_value=saved))
    cleanup = AsyncMock()
    monkeypatch.setattr(route, "discard_plan_attachment", cleanup)
    monkeypatch.setattr(route, "record_audit_log", AsyncMock(side_effect=RuntimeError("audit failed")))
    with pytest.raises(RuntimeError):
        await submit(conn, student(), UploadFile(filename="example.pdf", file=BytesIO(b"test")))
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()
    cleanup.assert_awaited_once()


def test_submission_upload_body_limits():
    assert _resolve_body_limit("POST", "/api/v2/submissions") == UPLOAD_MAX_BODY_BYTES
    assert _resolve_body_limit("POST", "/api/v2/submissions/") == UPLOAD_MAX_BODY_BYTES
    assert _resolve_body_limit("GET", "/api/v2/submissions") == DEFAULT_MAX_BODY_BYTES
    assert _resolve_body_limit("POST", "/api/v2/submissions/batch") == DEFAULT_MAX_BODY_BYTES

    assert _resolve_body_limit("POST", "/api/v2/submissions/excel") == DEFAULT_MAX_BODY_BYTES + 64 * 1024
    assert _resolve_body_limit("POST", "/api/v2/submissions/excel/") == DEFAULT_MAX_BODY_BYTES + 64 * 1024
    assert _resolve_body_limit("GET", "/api/v2/submissions/excel") == DEFAULT_MAX_BODY_BYTES
    assert _resolve_body_limit("POST", "/api/v2/submissions/excel/extra") == DEFAULT_MAX_BODY_BYTES
