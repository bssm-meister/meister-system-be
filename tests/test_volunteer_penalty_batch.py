"""BE-4b: POST /api/v2/volunteer/penalty-offset/batch 계약·권한·원자성 테스트."""

import pytest
from pydantic import ValidationError
from test_volunteer_awards import AwardConn
from test_volunteer_plans import headers
from test_volunteer_records import client as record_client

from schemas.volunteer_actions import PenaltyBatchCreate
from services import volunteer_awards as service

client = record_client
pytestmark = pytest.mark.security
BASE = "/api/v2/volunteer/penalty-offset/batch"


@pytest.fixture
def plan_conn(db_state):
    db_state.volunteer_records.clear()
    db_state.notifications.clear()
    return AwardConn(db_state)


def payload(**changes):
    return {
        "student_ids": [101, 102],
        "volunteer_hours": 4,
        "activity_date": "2026-12-14",
        "reason": "선도위원회 봉사 이수",
        **changes,
    }


def test_penalty_batch_schema_validation():
    with pytest.raises(ValidationError):
        PenaltyBatchCreate.model_validate(payload(student_ids=[]))
    with pytest.raises(ValidationError):
        PenaltyBatchCreate.model_validate(payload(student_ids=[101, 101]))
    with pytest.raises(ValidationError):
        PenaltyBatchCreate.model_validate(payload(student_ids=list(range(1, 102))))
    with pytest.raises(ValidationError):
        PenaltyBatchCreate.model_validate(payload(volunteer_hours=8.5))


async def test_penalty_batch_admin_success(client, db_state):
    r = await client.post(BASE, headers=headers(db_state, "admin01"), json=payload(student_ids=[102, 101]))
    assert r.status_code == 201, r.text
    data = r.json()["data"]
    assert data["total_count"] == 2 and data["success_count"] == 2 and data["failure_count"] == 0
    assert [row["student_id"] for row in data["records"]] == [101, 102]
    for row in data["records"]:
        assert row["is_disciplinary"] is True
        assert row["is_counted_as_volunteer"] is False
        assert row["title"] == "징계 봉사 이수"
        assert row["location_type"] == "INSCHOOL"
        assert row["category"] == "GENERAL"
        assert row["organization"] == "학교"
    assert len(db_state.volunteer_records) == 2
    assert len(db_state.notifications) == 2
    assert len(db_state.system_audit_logs) == 2


async def test_penalty_batch_class_scoped_for_homeroom_and_blocked_for_student(client, db_state):
    # homeroom21 owns 101 only -> 102 triggers 403 and atomically rolls back nothing inserted
    r = await client.post(BASE, headers=headers(db_state, "homeroom21"), json=payload(student_ids=[101, 102]))
    assert r.status_code == 403, r.text
    assert not db_state.volunteer_records and not db_state.notifications and not db_state.system_audit_logs

    # homeroom21 succeeds for own student
    r = await client.post(BASE, headers=headers(db_state, "homeroom21"), json=payload(student_ids=[101]))
    assert r.status_code == 201, r.text
    assert len(db_state.volunteer_records) == 1

    # student forbidden
    assert (await client.post(BASE, headers=headers(db_state, "student21"), json=payload(student_ids=[101]))).status_code == 403


async def test_penalty_batch_validation_and_missing_student_atomic(client, db_state):
    # hours > 8 rejected
    assert (
        await client.post(BASE, headers=headers(db_state, "admin01"), json=payload(volunteer_hours=9))
    ).status_code in {400, 422}
    # missing student -> 404 and zero inserts
    assert (
        await client.post(BASE, headers=headers(db_state, "admin01"), json=payload(student_ids=[101, 999999]))
    ).status_code == 404
    assert not db_state.volunteer_records and not db_state.notifications and not db_state.system_audit_logs


async def test_penalty_batch_audit_failure_rolls_back_all(client, db_state, monkeypatch):
    from core.exceptions import AppException, ErrorCode

    original = service.audit
    calls = 0

    async def fail_second(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise AppException(ErrorCode.INTERNAL_SERVER_ERROR)
        return await original(*args, **kwargs)

    monkeypatch.setattr(service, "audit", fail_second)
    r = await client.post(BASE, headers=headers(db_state, "admin01"), json=payload())
    assert r.status_code == 500 and calls == 2
    assert not db_state.volunteer_records and not db_state.notifications and not db_state.system_audit_logs
