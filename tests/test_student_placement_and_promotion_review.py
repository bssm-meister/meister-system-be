"""Tests for student placement editing (ACTIVE/GRACE_PERIOD) and promotion review placement updates."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from core.database import get_redis
from core.exceptions import AppException, ErrorCode
from core.security import create_access_token
from main import app
from schemas.accounts import StudentPlacementUpdate
from schemas.promotions import Review
from services import accounts as account_service
from services import promotions as promotion_service


def test_student_placement_update_schema_validation():
    ok = StudentPlacementUpdate(year=2027, grade=2, class_no=3, number=15)
    assert ok.year == 2027
    assert ok.grade == 2
    assert ok.class_no == 3
    assert ok.number == 15

    with pytest.raises(ValidationError):
        StudentPlacementUpdate(grade=4, class_no=1, number=1)
    with pytest.raises(ValidationError):
        StudentPlacementUpdate(grade=1, class_no=0, number=1)
    with pytest.raises(ValidationError):
        StudentPlacementUpdate(grade=1, class_no=1, number=128)
    with pytest.raises(ValidationError):
        StudentPlacementUpdate(grade=1, class_no=1, number=1, extra=True)


def test_promotion_review_schema_placement_validation():
    ok = Review(
        roster_token="tok_123",
        enrollment_status="ENROLLED",
        next_grade=2,
        next_class=3,
        next_number=10,
    )
    assert ok.next_grade == 2

    with pytest.raises(ValidationError):
        Review(roster_token="tok_123", enrollment_status="ENROLLED", next_grade=2, next_class=3)

    with pytest.raises(ValidationError):
        Review(
            roster_token="tok_123",
            enrollment_status="LEAVE",
            next_grade=2,
            next_class=3,
            next_number=10,
        )


def test_student_placement_route_registered_and_secured():
    schema = app.openapi()["paths"]
    path = "/api/v2/admin/users/{user_uuid}/student-placement"
    assert path in schema
    assert "patch" in schema[path]
    assert schema[path]["patch"]["security"]


async def test_update_student_placement_allows_grace_period_and_updates_record(monkeypatch):
    target_uuid = str(uuid4())
    actor = SimpleNamespace(uuid=str(uuid4()), id="admin01", name="관리자", role="admin")
    executed: list[tuple[str, tuple]] = []

    class FakeCursor:
        def __init__(self):
            self._queue = [
                {"year_id": 2, "year": 2027, "status": "GRACE_PERIOD"},
                {"uuid": target_uuid, "student_id": 42},
                {"record_id": 99, "grade": 2, "class_no": 1, "number": 5, "department": "SW"},
                None,
            ]

        async def execute(self, sql, params=()):
            executed.append((" ".join(sql.split()), params))

        async def fetchone(self):
            return self._queue.pop(0) if self._queue else None

    class FakeOp:
        def __init__(self, *_args, **_kwargs):
            self.cur = FakeCursor()

        async def __aenter__(self):
            return None, self.cur

        async def __aexit__(self, *_args):
            return False

    monkeypatch.setattr(account_service, "operation", lambda *a, **kw: FakeOp(*a, **kw))

    result = await account_service.update_student_placement(
        actor,
        "127.0.0.1",
        target_uuid,
        StudentPlacementUpdate(year=2027, grade=2, class_no=4, number=12),
    )
    assert result["year"] == 2027
    assert result["grade"] == 2
    assert result["class_no"] == 4
    assert result["number"] == 12
    assert any("UPDATE student_academic_records" in sql for sql, _ in executed)


async def test_update_student_placement_rejects_closed_year_and_duplicate_seat(monkeypatch):
    target_uuid = str(uuid4())
    actor = SimpleNamespace(uuid=str(uuid4()), id="admin01", name="관리자", role="admin")

    class ClosedCursor:
        async def execute(self, sql, params=()):
            return None

        async def fetchone(self):
            return {"year_id": 1, "year": 2025, "status": "CLOSED"}

    class FakeOp:
        def __init__(self, cur):
            self.cur = cur

        async def __aenter__(self):
            return None, self.cur

        async def __aexit__(self, *_args):
            return False

    monkeypatch.setattr(account_service, "operation", lambda *a, **kw: FakeOp(ClosedCursor()))
    with pytest.raises(AppException) as exc:
        await account_service.update_student_placement(
            actor,
            "127.0.0.1",
            target_uuid,
            StudentPlacementUpdate(year=2025, grade=1, class_no=1, number=1),
        )
    assert exc.value.error_code == ErrorCode.INACTIVE_YEAR

    class DuplicateSeatCursor:
        def __init__(self):
            self._queue = [
                {"year_id": 2, "year": 2027, "status": "GRACE_PERIOD"},
                {"uuid": target_uuid, "student_id": 42},
                {"record_id": 99, "grade": 2, "class_no": 1, "number": 5, "department": "SW"},
                {"student_id": 77},
            ]

        async def execute(self, sql, params=()):
            return None

        async def fetchone(self):
            return self._queue.pop(0) if self._queue else None

    monkeypatch.setattr(account_service, "operation", lambda *a, **kw: FakeOp(DuplicateSeatCursor()))
    with pytest.raises(AppException) as dup_exc:
        await account_service.update_student_placement(
            actor,
            "127.0.0.1",
            target_uuid,
            StudentPlacementUpdate(year=2027, grade=2, class_no=1, number=6),
        )
    assert dup_exc.value.error_code == ErrorCode.CONFLICT


async def test_promotion_review_updates_next_placement_and_rejects_duplicate(monkeypatch):
    actor = SimpleNamespace(uuid=str(uuid4()), id="admin01", name="관리자", role="admin")
    executed: list[tuple[str, tuple]] = []

    class FakeTx:
        def __init__(self, cur):
            self.cur = cur

        async def __aenter__(self):
            return self.cur

        async def __aexit__(self, *_args):
            return False

    class SuccessCursor:
        def __init__(self):
            self._queue = [
                {"year": 2027},
                {"prev_grade": 1, "next_grade": 2, "next_class": 1, "next_number": 3},
                None,
            ]

        async def execute(self, sql, params=()):
            executed.append((" ".join(sql.split()), params))

        async def fetchone(self):
            return self._queue.pop(0) if self._queue else None

    async def fake_get_batch(_cur, _actor, _year, _token):
        return {"batch_id": 10, "previewed_at": "2026-12-29T00:00:00"}, 1, 2

    monkeypatch.setattr(promotion_service, "get_batch", fake_get_batch)
    monkeypatch.setattr(promotion_service, "transaction", lambda *a, **kw: FakeTx(SuccessCursor()))

    res = await promotion_service.review(
        None,
        actor,
        42,
        Review(roster_token="tok_123", enrollment_status="ENROLLED", next_grade=2, next_class=4, next_number=9),
        "127.0.0.1",
    )
    assert res.next_grade == 2
    assert res.next_class == 4
    assert res.next_number == 9
    assert any("SET change_type=%s,next_grade=%s,next_class=%s,next_number=%s" in sql for sql, _ in executed)

    class DupCursor:
        def __init__(self):
            self._queue = [
                {"year": 2027},
                {"prev_grade": 1, "next_grade": 2, "next_class": 1, "next_number": 3},
                {"student_id": 99},
            ]

        async def execute(self, sql, params=()):
            return None

        async def fetchone(self):
            return self._queue.pop(0) if self._queue else None

    monkeypatch.setattr(promotion_service, "transaction", lambda *a, **kw: FakeTx(DupCursor()))
    with pytest.raises(AppException) as dup_exc:
        await promotion_service.review(
            None,
            actor,
            42,
            Review(roster_token="tok_123", enrollment_status="ENROLLED", next_grade=2, next_class=4, next_number=9),
            "127.0.0.1",
        )
    assert dup_exc.value.error_code == ErrorCode.CONFLICT


async def test_patch_student_placement_http_endpoint(monkeypatch, db_conn, redis_wrapper):
    from services import volunteer_db

    async def session():
        yield db_conn

    monkeypatch.setattr(volunteer_db, "get_db", session)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)
    target_uuid = str(uuid4())
    admin = next(u for u in db_conn.state.users if u["id"] == "admin01")
    token = create_access_token(admin["uuid"])

    monkeypatch.setattr(
        account_service,
        "update_student_placement",
        AsyncMock(
            return_value={
                "user_uuid": target_uuid,
                "student_id": 42,
                "year": 2027,
                "grade": 2,
                "class_no": 3,
                "number": 8,
                "department": "SW",
                "updated_at": "2026-12-29T20:00:00+09:00",
            }
        ),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        res = await client.patch(
            f"/api/v2/admin/users/{target_uuid}/student-placement",
            headers={"Authorization": f"Bearer {token}"},
            json={"year": 2027, "grade": 2, "class_no": 3, "number": 8},
        )

    assert res.status_code == 200
    body = res.json()
    assert body["data"]["grade"] == 2
    assert body["data"]["class_no"] == 3
    assert body["data"]["number"] == 8
