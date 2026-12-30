from datetime import date
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError
from starlette.requests import Request

from core.authorization import Actor
from core.exceptions import AppException, ErrorCode
from routers import submission_committee_deliberate as route


def database():
    conn, cur = MagicMock(), MagicMock()
    conn.autocommit, conn.commit, conn.rollback = AsyncMock(), AsyncMock(), AsyncMock()
    cur.execute = AsyncMock()
    cur.rowcount = 1
    row = {
        "student_id": 2, "status_code": 3, "approval_stage": "TEACHER_CONFIRMED",
        "version": 1, "granted_score": 20, "activity_date": date(2026, 4, 1),
        "grade": 2, "year_id": 1, "year_status": "ACTIVE",
    }
    cur.fetchone = AsyncMock(side_effect=[{"year_id": 1, "version": 1}, {"status": "ACTIVE"}, row])
    cur.test_row = row
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)
    return conn, cur


async def deliberate(conn, resolution):
    actor = Actor(uuid="admin", id="admin", name="관리자", role="admin", role_code=2)
    request = Request({"type": "http", "headers": [], "client": ("127.0.0.1", 1234)})
    return await route.committee_deliberate(
        route.CommitteeRequest(submission_ids=[5], resolution=resolution), request, actor, conn, None,
    )


@pytest.fixture(autouse=True)
def dependencies(monkeypatch):
    monkeypatch.setattr(route, "check_rate_limit", AsyncMock())
    monkeypatch.setattr(route, "record_audit_log", AsyncMock())


@pytest.mark.parametrize(("resolution", "expected_status", "expected_stage", "expected_score"), [
    ("PASSED", 7, "COMMITTEE_APPROVED", 20),
    ("REJECTED", 4, "REJECTED", 0),
])
async def test_decision_preserves_or_removes_score(resolution, expected_status, expected_stage, expected_score):
    conn, cur = database()
    result = await deliberate(conn, resolution)
    sql, params = cur.execute.await_args_list[2].args
    assert "u.is_deleted=FALSE" in sql and "st.retention_until >= %s" in sql
    assert "FOR UPDATE" in sql and sql.count("%s") == len(params)
    assert result.data.stage == expected_stage
    assert cur.execute.await_args_list[3].args[1][:3] == (expected_status, expected_stage, expected_score)
    conn.commit.assert_awaited_once()


async def test_audit_failure_rolls_back(monkeypatch):
    conn, _ = database()
    monkeypatch.setattr(route, "record_audit_log", AsyncMock(side_effect=RuntimeError("audit failure")))
    with pytest.raises(RuntimeError):
        await deliberate(conn, "PASSED")
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


def test_duplicate_ids_rejected():
    with pytest.raises(ValidationError):
        route.CommitteeRequest(submission_ids=[5, 5], resolution="PASSED")


async def test_unconfirmed_submission_fails():
    conn, cur = database()
    cur.test_row["status_code"] = 1
    with pytest.raises(AppException) as error:
        await deliberate(conn, "PASSED")
    assert error.value.error_code == ErrorCode.VALIDATION_ERROR
    conn.rollback.assert_awaited_once()


async def test_passed_month_does_not_check_month_closure():
    conn, cur = database()
    cur.test_row["grade"] = 3
    await deliberate(conn, "PASSED")
    assert not any("monthly_evaluation_closures" in call.args[0] for call in cur.execute.await_args_list)
    conn.commit.assert_awaited_once()


async def test_rejection_in_closed_month_is_blocked():
    conn, cur = database()
    cur.test_row["grade"] = 3
    row = cur.test_row
    cur.fetchone.side_effect = [{"year_id": 1, "version": 1}, {"status": "ACTIVE"}, row, {"is_closed": True}]
    with pytest.raises(AppException) as error:
        await deliberate(conn, "REJECTED")
    assert error.value.error_code == ErrorCode.EVALUATION_PERIOD_CLOSED
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


def test_extra_fields_rejected():
    with pytest.raises(ValidationError):
        route.CommitteeRequest(submission_ids=[5], resolution="PASSED", injected=True)
