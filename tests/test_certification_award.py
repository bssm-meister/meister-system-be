from datetime import date
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError
from starlette.requests import Request

from core.authorization import Actor
from core.exceptions import AppException, ErrorCode
from routers import certification_award as route


def database(submissions=None):
    conn, cur = MagicMock(), MagicMock()
    conn.autocommit, conn.commit, conn.rollback = AsyncMock(), AsyncMock(), AsyncMock()
    cur.execute = AsyncMock()
    cur.fetchone = AsyncMock(side_effect=[{"student_id": 1}, None])
    cur.fetchall = AsyncMock(return_value=submissions if submissions is not None else [
        {"submission_id": 3, "status_code": 7, "version": 2},
    ])
    cur.rowcount = 1
    cur.lastrowid = 12
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)
    return conn, cur


@pytest.fixture(autouse=True)
def dependencies(monkeypatch):
    monkeypatch.setattr(route, "check_rate_limit", AsyncMock())
    monkeypatch.setattr(route, "record_audit_log", AsyncMock())
    monkeypatch.setattr(route, "cumulative_record", AsyncMock(return_value=[{"year_id": 2, "year": 2026, "grade": 3}]))
    monkeypatch.setattr(route, "load_cumulative_status", AsyncMock(return_value={"graduation_cert_eligible": True}))


async def run(conn):
    actor = Actor(uuid="admin", id="admin", name="관리자", role="admin", role_code=2)
    request = Request({"type": "http", "headers": [], "client": ("127.0.0.1", 1234)})
    return await route.award_certificates(route.AwardRequest(student_ids=[1], award_date=date(2027, 2, 10)),
                                          request, actor, conn, None)


async def test_award_uses_persisted_id_and_promotes_approved_submissions():
    conn, cur = database()
    result = await run(conn)
    assert result.data.serial_numbers[0].serial_no == "BSSM-MEISTER-2026-0012"
    assert any("status_code=8" in call.args[0] for call in cur.execute.await_args_list)
    conn.commit.assert_awaited_once()


async def test_teacher_approved_submission_allows_award():
    conn, cur = database([{"submission_id": 3, "status_code": 3, "version": 2}])
    result = await run(conn)
    assert result.data.awarded_students_count == 1
    assert not any("status_code=8" in call.args[0] for call in cur.execute.await_args_list)
    conn.commit.assert_awaited_once()


async def test_audit_failure_rolls_back_award(monkeypatch):
    conn, _ = database()
    monkeypatch.setattr(route, "record_audit_log", AsyncMock(side_effect=RuntimeError("audit failed")))
    with pytest.raises(RuntimeError):
        await run(conn)
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


def test_duplicate_students_rejected():
    with pytest.raises(ValidationError):
        route.AwardRequest(student_ids=[1, 1], award_date=date(2027, 2, 10))


async def test_existing_award_returns_conflict_without_changing_submissions():
    conn, cur = database()
    cur.fetchone.side_effect = [{"student_id": 1}, {"award_id": 12}]
    with pytest.raises(AppException) as error:
        await run(conn)
    assert error.value.error_code == ErrorCode.CONFLICT
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


async def test_legacy_awarded_submission_without_certificate_blocks_duplicate():
    conn, _ = database([{"submission_id": 3, "status_code": 8, "version": 3}])
    with pytest.raises(AppException) as error:
        await run(conn)
    assert error.value.error_code == ErrorCode.VALIDATION_ERROR
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


def test_boolean_student_id_is_rejected():
    with pytest.raises(ValidationError):
        route.AwardRequest(student_ids=[True], award_date=date(2027, 2, 10))


def test_openapi_camel_case_request_is_accepted():
    body = route.AwardRequest(studentIds=[1], awardDate="2027-02-10", certificateSerialPrefix="BSSM-", year=2026)
    assert body.student_ids == [1]
    assert body.award_date == date(2027, 2, 10)
    assert body.serial_prefix == "BSSM-"
    assert body.year == 2026


async def test_award_allows_grade_1_and_unqualified_without_submissions(monkeypatch):
    conn, _ = database([])
    monkeypatch.setattr(route, "cumulative_record", AsyncMock(return_value=[{"year_id": 2, "year": 2026, "grade": 1}]))
    monkeypatch.setattr(route, "load_cumulative_status", AsyncMock(return_value={"graduation_cert_eligible": False}))
    result = await run(conn)
    assert result.data.awarded_students_count == 1
    assert result.data.serial_numbers[0].serial_no == "BSSM-MEISTER-2026-0012"
    conn.commit.assert_awaited_once()
