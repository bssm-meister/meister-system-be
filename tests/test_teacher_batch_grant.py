from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from core.exceptions import AppException, ErrorCode
from routers import teacher_batch_grant as route
from schemas.teacher_batch_grant import BatchGrant


def test_batch_accepts_documented_aliases_and_rejects_duplicate_students():
    payload = BatchGrant(studentIds=[12, 13], itemId=4, score=20, detail="활동")
    assert (payload.student_ids, payload.item_id, payload.content) == ([12, 13], 4, "활동")
    with pytest.raises(ValidationError):
        BatchGrant(student_ids=[12, 12], item_id=4, score=20)


def test_batch_entries_validation_rules():
    u1, u2 = uuid4(), uuid4()
    payload = BatchGrant(
        itemId=4,
        entries=[
            {"studentId": 12, "score": "10.50", "detail": "A", "activityDate": "2026-04-01", "comment": "좋음"},
            {"studentUuid": str(u1), "score": 15},
        ],
    )
    assert len(payload.entries) == 2
    assert payload.entries[0].student_id == 12
    assert payload.entries[0].score == Decimal("10.50")
    assert payload.entries[0].content == "A"
    assert payload.entries[0].activity_date == date(2026, 4, 1)
    assert payload.entries[1].student_uuid == u1

    # both student_ids and entries
    with pytest.raises(ValidationError):
        BatchGrant(student_ids=[1], item_id=4, score=10, entries=[{"student_id": 2, "score": 5}])
    # neither
    with pytest.raises(ValidationError):
        BatchGrant(item_id=4, score=10)
    # legacy without score
    with pytest.raises(ValidationError):
        BatchGrant(student_ids=[1], item_id=4)
    # entry with both identifiers
    with pytest.raises(ValidationError):
        BatchGrant(item_id=4, entries=[{"student_id": 1, "student_uuid": str(u1), "score": 5}])
    # entry with neither identifier
    with pytest.raises(ValidationError):
        BatchGrant(item_id=4, entries=[{"score": 5}])
    # duplicate student_id in entries
    with pytest.raises(ValidationError):
        BatchGrant(item_id=4, entries=[{"student_id": 1, "score": 5}, {"student_id": 1, "score": 8}])
    # duplicate student_uuid in entries
    with pytest.raises(ValidationError):
        BatchGrant(
            item_id=4,
            entries=[{"student_uuid": str(u2), "score": 5}, {"student_uuid": str(u2), "score": 8}],
        )


async def test_partial_failure_continues_and_never_consumes_temporary_items(monkeypatch):
    grant = AsyncMock(side_effect=[None, AppException(ErrorCode.USER_NOT_FOUND), None])
    guard = AsyncMock()
    monkeypatch.setattr(route, "check_rate_limit", AsyncMock())
    monkeypatch.setattr(route, "academic_year", AsyncMock(return_value={"year_id": 1, "year": 2026}))
    monkeypatch.setattr(route, "authorize_student_access", guard)
    monkeypatch.setattr(route, "grant_direct", grant)
    monkeypatch.setattr(route, "get_client_ip", lambda request: None)
    response = await route.teacher_batch_grant(
        BatchGrant(student_ids=[12, 13, 14], item_id=4, score=20), None,
        actor=SimpleNamespace(uuid="teacher", role="teacher"), conn=object(), redis=object(),
    )
    assert (response.data.registered_count, response.data.failed_student_ids) == (2, [13])
    assert response.data.failures[0].code == "USER_NOT_FOUND"
    assert guard.await_count == 3
    assert all(call.kwargs["allow_temporary"] is False for call in grant.await_args_list)


async def test_entries_mode_differential_scores_uuid_resolution_and_activity_date(monkeypatch):
    known_uuid = uuid4()
    missing_uuid = uuid4()
    cur = MagicMock()
    cur.execute = AsyncMock()
    cur.fetchone = AsyncMock(side_effect=[{"student_id": 22}, None])
    conn = MagicMock()
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)

    grant = AsyncMock()
    guard = AsyncMock()
    monkeypatch.setattr(route, "check_rate_limit", AsyncMock())
    monkeypatch.setattr(route, "academic_year", AsyncMock(return_value={"year_id": 1, "year": 2026}))
    monkeypatch.setattr(route, "authorize_student_access", guard)
    monkeypatch.setattr(route, "grant_direct", grant)
    monkeypatch.setattr(route, "get_client_ip", lambda request: "127.0.0.1")

    future_day = date.today() + timedelta(days=30)
    body = BatchGrant(
        item_id=4,
        content="공통 내용",
        activity_date=date(2026, 4, 10),
        comment="공통 코멘트",
        entries=[
            {"student_id": 11, "score": 10, "content": "개별 내용"},
            {"student_uuid": str(known_uuid), "score": 25, "activity_date": date(2026, 4, 12), "comment": "개별 코멘트"},
            {"student_uuid": str(missing_uuid), "score": 5},
            {"student_id": 33, "score": 12, "activity_date": future_day},
        ],
    )
    response = await route.teacher_batch_grant(
        body, None, actor=SimpleNamespace(uuid="teacher", role="teacher"), conn=conn, redis=object()
    )
    data = response.data
    assert data.registered_count == 2
    assert data.failed_count == 2
    assert data.failed_student_ids == [33]
    assert [(f.student_id, f.student_uuid, f.code) for f in data.failures] == [
        (None, str(missing_uuid), "USER_NOT_FOUND"),
        (33, None, "VALIDATION_ERROR"),
    ]
    assert grant.await_count == 2
    first_call = grant.await_args_list[0]
    assert first_call.args[2].student_id == 11
    assert first_call.args[2].score == Decimal(10)
    assert first_call.args[2].content == "개별 내용"
    assert first_call.kwargs["activity_date"] == date(2026, 4, 10)
    assert first_call.kwargs["comment"] == "공통 코멘트"
    assert first_call.kwargs["allow_temporary"] is False

    second_call = grant.await_args_list[1]
    assert second_call.args[2].student_id == 22
    assert second_call.args[2].score == Decimal(25)
    assert second_call.args[2].content == "공통 내용"
    assert second_call.kwargs["activity_date"] == date(2026, 4, 12)
    assert second_call.kwargs["comment"] == "개별 코멘트"
