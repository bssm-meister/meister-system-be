"""BE-1 & R6 tests: PATCH /api/v2/admin/users/{user_uuid}/teacher-role and Account teacher fields."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from core.audit import AuditAction
from core.authorization import ALL_DELEGATED_PERMISSIONS
from core.database import get_redis
from core.exceptions import AppException, ErrorCode
from core.security import create_access_token
from main import app
from schemas.accounts import Account, TeacherRoleUpdate, TeacherRoleView
from services import accounts as account_service


def test_teacher_role_update_schema_validation():
    ok = TeacherRoleUpdate(
        year=2026,
        position="정담임",
        grade=2,
        class_no=3,
    )
    assert ok.position == "정담임"
    assert ok.delegated_permissions is None

    plain = TeacherRoleUpdate(position="일반교사")
    assert plain.grade is None and plain.class_no is None and plain.delegated_permissions is None

    # R6: Manual delegated_permissions is rejected even if valid list or empty list
    for perms in ([], ["EXCEL_UPLOAD"], ["EXCEL_UPLOAD", "BATCH_CONFIRM"], ["SUPER_ADMIN"]):
        with pytest.raises(ValidationError):
            TeacherRoleUpdate(
                position="정담임",
                grade=1,
                class_no=1,
                delegated_permissions=perms,
            )

    # 일반교사 cannot have grade or class_no
    with pytest.raises(ValidationError):
        TeacherRoleUpdate(position="일반교사", grade=1)
    with pytest.raises(ValidationError):
        TeacherRoleUpdate(position="일반교사", class_no=2)

    # 정담임 / 부담임 require both grade and class_no
    with pytest.raises(ValidationError):
        TeacherRoleUpdate(position="정담임", grade=1)
    with pytest.raises(ValidationError):
        TeacherRoleUpdate(position="부담임", class_no=1)
    with pytest.raises(ValidationError):
        TeacherRoleUpdate(position="정담임")

    # Extra field rejected (StrictBaseModel)
    with pytest.raises(ValidationError):
        TeacherRoleUpdate(position="일반교사", role=2)


def test_account_schema_defaults_and_teacher_fields():
    student = Account(
        uuid=str(uuid4()),
        id="stu**",
        name="홍*동",
        email="s***@bssm.hs.kr",
        role="student",
        is_deleted=False,
        must_change_password=False,
        grade=2,
        class_no=1,
        number=1,
        created_at="2026-03-01T09:00:00+09:00",
    )
    assert student.position is None
    assert student.delegated_permissions == []

    teacher = Account(
        uuid=str(uuid4()),
        id="tch**",
        name="김*사",
        email="t***@bssm.hs.kr",
        role="teacher",
        is_deleted=False,
        must_change_password=False,
        grade=2,
        class_no=1,
        number=None,
        position="정담임",
        delegated_permissions=list(ALL_DELEGATED_PERMISSIONS),
        created_at="2026-03-01T09:00:00+09:00",
    )
    assert teacher.position == "정담임"
    assert teacher.delegated_permissions == list(ALL_DELEGATED_PERMISSIONS)


def test_teacher_role_route_registered_and_secured():
    schema = app.openapi()["paths"]
    path = "/api/v2/admin/users/{user_uuid}/teacher-role"
    assert path in schema
    assert "patch" in schema[path]
    assert schema[path]["patch"]["security"]


async def test_update_teacher_role_displaces_homeroom_and_auto_grants_all_permissions(monkeypatch):
    target_uuid = str(uuid4())
    actor = SimpleNamespace(uuid=str(uuid4()), id="admin01", name="관리자", role="admin")
    executed: list[tuple[str, tuple]] = []
    audit_calls: list[dict] = []
    op_details: dict = {}

    class FakeCursor:
        def __init__(self):
            self._queue = [
                {"year_id": 10, "year": 2026, "status": "ACTIVE"},  # academic_years
                {"uuid": target_uuid, "teachers_id": 7},  # users JOIN teachers
                {"position": "일반교사", "grade": None, "class_no": None, "is_active": True},  # prev assignment
                [{"permission_code": "EXCEL_UPLOAD"}],  # prev perms
                [{"teacher_id": 5}],  # displaced teachers
            ]

        async def execute(self, sql, params=()):
            executed.append((sql, params))

        async def executemany(self, sql, seq):
            executed.append((sql, tuple(seq)))

        async def fetchone(self):
            return self._queue.pop(0)

        async def fetchall(self):
            return self._queue.pop(0)

    cur = FakeCursor()

    @asynccontextmanager
    async def fake_op(_actor, _ip, action, kind, target_id, details):
        assert action == AuditAction.ROLE_CHANGE.value
        assert kind == "USER"
        assert target_id == target_uuid
        yield object(), cur
        op_details.update(details)

    async def fake_audit(_conn, **kwargs):
        audit_calls.append(kwargs)

    monkeypatch.setattr(account_service, "operation", fake_op)
    monkeypatch.setattr(account_service, "record_audit_log", fake_audit)

    body = TeacherRoleUpdate(
        position="정담임",
        grade=2,
        class_no=1,
    )
    result = await account_service.update_teacher_role(actor, "127.0.0.1", target_uuid, body)
    validated = TeacherRoleView.model_validate(result)
    assert validated.user_uuid == target_uuid
    assert validated.teacher_id == 7
    assert validated.year == 2026
    assert validated.position == "정담임"
    assert validated.grade == 2
    assert validated.class_no == 1
    assert validated.delegated_permissions == list(ALL_DELEGATED_PERMISSIONS)

    # Displaced previous homeroom teacher 5
    assert any("SET is_active=FALSE" in sql for sql, _ in executed)
    # Upserted teacher_yearly_assignments
    assert any("INSERT INTO teacher_yearly_assignments" in sql and "ON DUPLICATE KEY UPDATE" in sql for sql, _ in executed)
    # Synced remaining 3 permissions for homeroom teacher
    inserts = [p for sql, p in executed if "INSERT INTO teacher_delegated_permissions" in sql]
    assert inserts == [
        (
            (7, "BATCH_CONFIRM", actor.uuid),
            (7, "COMMITTEE_DELIBERATE", actor.uuid),
            (7, "DEMERIT_ALERT_RECEIVER", actor.uuid),
        )
    ]

    assert op_details["after"]["delegated_permissions"] == list(ALL_DELEGATED_PERMISSIONS)
    assert op_details["displaced_teacher_ids"] == [5]
    assert len(audit_calls) == 1
    assert audit_calls[0]["action_type"] == AuditAction.DELEGATED_PERMISSION_CHANGE.value


async def test_update_teacher_role_rejects_closed_year_and_missing_teacher(monkeypatch):
    actor = SimpleNamespace(uuid=str(uuid4()), id="admin01", name="관리자", role="admin")
    target_uuid = str(uuid4())

    def make_op(rows):
        queue = list(rows)
        cur = AsyncMock()
        cur.fetchone.side_effect = lambda: queue.pop(0)

        @asynccontextmanager
        async def fake_op(*_args, **_kwargs):
            yield object(), cur

        return fake_op

    # CLOSED year -> INACTIVE_YEAR
    monkeypatch.setattr(
        account_service,
        "operation",
        make_op([{"year_id": 1, "year": 2024, "status": "CLOSED"}]),
    )
    body = TeacherRoleUpdate(year=2024, position="일반교사")
    with pytest.raises(AppException) as err:
        await account_service.update_teacher_role(actor, "127.0.0.1", target_uuid, body)
    assert err.value.error_code == ErrorCode.INACTIVE_YEAR

    # Missing or non-teacher user -> NOT_FOUND
    monkeypatch.setattr(
        account_service,
        "operation",
        make_op([{"year_id": 2, "year": 2026, "status": "ACTIVE"}, None]),
    )
    with pytest.raises(AppException) as err2:
        await account_service.update_teacher_role(actor, "127.0.0.1", target_uuid, TeacherRoleUpdate(position="일반교사"))
    assert err2.value.error_code == ErrorCode.NOT_FOUND

    # Service-level rejection if delegated_permissions is passed via construct
    manual_body = TeacherRoleUpdate.model_construct(
        year=2026, position="일반교사", grade=None, class_no=None, delegated_permissions=["EXCEL_UPLOAD"]
    )
    with pytest.raises(AppException) as err3:
        await account_service.update_teacher_role(actor, "127.0.0.1", target_uuid, manual_body)
    assert err3.value.error_code == ErrorCode.VALIDATION_ERROR


async def test_update_teacher_role_clears_stale_permissions_for_regular(monkeypatch):
    target_uuid = str(uuid4())
    actor = SimpleNamespace(uuid=str(uuid4()), id="admin01", name="관리자", role="admin")
    executed: list[tuple[str, tuple]] = []
    audit_calls: list[dict] = []

    class FakeCursor:
        def __init__(self):
            self._queue = [
                {"year_id": 9, "year": 2025, "status": "GRACE_PERIOD"},
                {"uuid": target_uuid, "teachers_id": 3},
                None,
                [{"permission_code": "DEMERIT_ALERT_RECEIVER"}],
            ]

        async def execute(self, sql, params=()):
            executed.append((sql, params))

        async def executemany(self, sql, seq):
            executed.append((sql, tuple(seq)))

        async def fetchone(self):
            return self._queue.pop(0)

        async def fetchall(self):
            return self._queue.pop(0)

    @asynccontextmanager
    async def fake_op(*_args, **_kwargs):
        yield object(), FakeCursor()

    monkeypatch.setattr(account_service, "operation", fake_op)
    monkeypatch.setattr(account_service, "record_audit_log", AsyncMock(side_effect=lambda *_a, **kw: audit_calls.append(kw)))

    body = TeacherRoleUpdate(year=2025, position="일반교사")
    res = await account_service.update_teacher_role(actor, "127.0.0.1", target_uuid, body)
    assert res["year"] == 2025
    assert res["position"] == "일반교사"
    assert res["delegated_permissions"] == []
    assert not any("SET is_active=FALSE" in sql for sql, _ in executed)
    assert any("DELETE FROM teacher_delegated_permissions" in sql for sql, _ in executed)
    assert len(audit_calls) == 1
    assert audit_calls[0]["details"]["removed"] == ["DEMERIT_ALERT_RECEIVER"]


async def test_users_populates_teacher_position_and_auto_delegated_permissions():
    t_uuid = str(uuid4())
    r_uuid = str(uuid4())
    s_uuid = str(uuid4())
    now = datetime(2026, 3, 1, 0, 0, 0)

    class FakeCursor:
        async def execute(self, _sql, _params=()):
            pass

        async def fetchone(self):
            return {"total": 3}

        async def fetchall(self):
            return [
                {
                    "uuid": t_uuid,
                    "id": "homeroom21",
                    "name": "김교사",
                    "email": "hr21@bssm.hs.kr",
                    "role": 1,
                    "is_deleted": 0,
                    "must_change_password": 0,
                    "grade": 2,
                    "class_no": 1,
                    "number": None,
                    "position": "정담임",
                    "teacher_id": 11,
                    "created_at": now,
                },
                {
                    "uuid": r_uuid,
                    "id": "normal_t",
                    "name": "이일반",
                    "email": "nt@bssm.hs.kr",
                    "role": 1,
                    "is_deleted": 0,
                    "must_change_password": 0,
                    "grade": None,
                    "class_no": None,
                    "number": None,
                    "position": "일반교사",
                    "teacher_id": 12,
                    "created_at": now,
                },
                {
                    "uuid": s_uuid,
                    "id": "student21",
                    "name": "이학생",
                    "email": "stu21@bssm.hs.kr",
                    "role": 0,
                    "is_deleted": 0,
                    "must_change_password": 0,
                    "grade": 2,
                    "class_no": 1,
                    "number": 1,
                    "position": None,
                    "teacher_id": None,
                    "created_at": now,
                },
            ]

    total, rows = await account_service.users(FakeCursor(), None, False, None, SimpleNamespace(size=20, offset=0))
    assert total == 3
    assert rows[0]["position"] == "정담임"
    assert rows[0]["delegated_permissions"] == list(ALL_DELEGATED_PERMISSIONS)
    assert "teacher_id" not in rows[0]
    assert rows[1]["position"] == "일반교사"
    assert rows[1]["delegated_permissions"] == []
    assert rows[2]["position"] is None
    assert rows[2]["delegated_permissions"] == []
    for row in rows:
        Account.model_validate(row)


@pytest.mark.security
async def test_teacher_role_endpoint_requires_admin(monkeypatch, db_conn, redis_wrapper):
    from services import volunteer_db

    async def session():
        yield db_conn

    monkeypatch.setattr(volunteer_db, "get_db", session)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)
    target_uuid = str(uuid4())
    payload = {"position": "일반교사"}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.patch(f"/api/v2/admin/users/{target_uuid}/teacher-role", json=payload)).status_code == 401

        for login_id in ("student21", "homeroom21"):
            user = next(u for u in db_conn.state.users if u["id"] == login_id)
            token = create_access_token(user["uuid"])
            resp = await client.patch(
                f"/api/v2/admin/users/{target_uuid}/teacher-role",
                json=payload,
                headers={"Authorization": f"Bearer {token}"},
            )
            assert resp.status_code == 403

        admin = next(u for u in db_conn.state.users if u["id"] == "admin01")
        token = create_access_token(admin["uuid"])
        # Invalid body returns 400 (manual delegated_permissions or missing grade/class_no)
        for bad_payload in (
            {"position": "정담임"},
            {"position": "정담임", "grade": 2, "class_no": 1, "delegated_permissions": ["EXCEL_UPLOAD"]},
        ):
            bad = await client.patch(
                f"/api/v2/admin/users/{target_uuid}/teacher-role",
                json=bad_payload,
                headers={"Authorization": f"Bearer {token}"},
            )
            assert bad.status_code == 400

        fake_res = {
            "user_uuid": target_uuid,
            "teacher_id": 7,
            "year": 2026,
            "position": "일반교사",
            "grade": None,
            "class_no": None,
            "delegated_permissions": [],
            "updated_at": "2026-03-01T09:00:00+09:00",
        }
        monkeypatch.setattr(account_service, "update_teacher_role", AsyncMock(return_value=fake_res))
        ok = await client.patch(
            f"/api/v2/admin/users/{target_uuid}/teacher-role",
            json=payload,
            headers={"Authorization": f"Bearer {token}"},
        )
        assert ok.status_code == 200
        data = ok.json()["data"]
        assert data["user_uuid"] == target_uuid
        assert data["position"] == "일반교사"
