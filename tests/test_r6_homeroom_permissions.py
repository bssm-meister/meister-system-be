"""R6 회귀 테스트: 정담임·부담임 위임 권한 자동 적용, 일반교사 차단 및 수동 권한 설정 거부."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
from unittest.mock import AsyncMock

import httpx
import pytest

from core.authorization import (
    ALL_DELEGATED_PERMISSIONS,
    _load_actor_from_db,
    require_delegated_permission,
)
from core.database import get_db, get_redis
from core.exceptions import AppException, ErrorCode
from core.security import create_access_token, hash_password_sync
from main import app
from routers import accounts as accounts_router
from services import volunteer_db, volunteer_imports
from services.volunteer_db import get_plan_database
from tests.conftest import FakeConn, FakeCursor


def _add_assistant_homeroom_teacher(db_state):
    """db_state에 부담임(2학년 1반) 계정을 추가하고 teacher_delegated_permissions는 비웁니다."""
    db_state.teacher_delegated_permissions.clear()
    assistant_uuid = "66666666-6666-6666-6666-666666666666"
    db_state.users.append(
        {
            "uuid": assistant_uuid,
            "id": "assistant21",
            "password": hash_password_sync("TeacherPass123!"),
            "email": "assistant21@bssm.hs.kr",
            "role": 1,
            "must_change_password": False,
            "password_changed_at": None,
            "password_reset_by": None,
            "last_login_at": None,
            "is_deleted": False,
        }
    )
    db_state.teachers.append(
        {
            "teachers_id": 14,
            "uuid": assistant_uuid,
            "name": "박부담임",
            "position": "부담임",
            "grade": 2,
            "class": 1,
            "email": "assistant21@bssm.hs.kr",
            "is_deleted": False,
        }
    )
    db_state.teacher_yearly_assignments.append(
        {
            "assignment_id": 2,
            "teacher_id": 14,
            "year_id": 1,
            "position": "부담임",
            "grade": 2,
            "class": 1,
            "is_active": True,
        }
    )
    return assistant_uuid


@pytest.mark.parametrize("login_id,expected_pos,expected_perms", [
    ("homeroom21", "정담임", list(ALL_DELEGATED_PERMISSIONS)),
    ("assistant21", "부담임", list(ALL_DELEGATED_PERMISSIONS)),
    ("normal_t", "일반교사", []),
])
async def test_r6_actor_login_me_and_admin_users_derive_permissions_by_position(
    db_state, db_conn, redis_wrapper, monkeypatch, login_id, expected_pos, expected_perms
):
    _add_assistant_homeroom_teacher(db_state)
    # 일반교사에 레거시 수동 권한 행이 남아 있어도 직책 기준으로 무시됨을 검증
    db_state.teacher_delegated_permissions.append(
        {
            "delegation_id": 99,
            "teacher_id": 12,
            "permission_code": "EXCEL_UPLOAD",
            "granted_by_uuid": "00000000-0000-0000-0000-000000000001",
        }
    )

    user = next(u for u in db_state.users if u["id"] == login_id)

    # 1) _load_actor_from_db
    actor = await _load_actor_from_db(
        db_conn, user["uuid"], jti="jti-1", iat=1.0, exp=9999999999, token="tok"
    )
    assert actor.position == expected_pos
    assert list(actor.delegated_permissions) == expected_perms

    # 2) /api/v2/auth/login & /api/v2/auth/me & /api/v2/admin/users
    class UsersListCursor:
        def __init__(self):
            self._res = []

        async def execute(self, sql, params=()):
            norm = " ".join(sql.upper().split())
            if "SELECT COUNT(*) AS TOTAL FROM USERS" in norm:
                self._res = [{"total": len(db_state.users)}]
            elif "SELECT U.UUID,U.ID," in norm:
                rows = []
                for u_row in db_state.users:
                    if u_row.get("is_deleted"):
                        continue
                    tc = next((t for t in db_state.teachers if t["uuid"] == u_row["uuid"]), None)
                    tya = (
                        next(
                            (
                                a
                                for a in db_state.teacher_yearly_assignments
                                if a["teacher_id"] == tc["teachers_id"] and a["year_id"] == 1 and a["is_active"]
                            ),
                            None,
                        )
                        if tc
                        else None
                    )
                    rows.append(
                        {
                            "uuid": u_row["uuid"],
                            "id": u_row["id"],
                            "name": tc["name"] if tc else u_row["id"],
                            "email": u_row.get("email"),
                            "role": u_row["role"],
                            "is_deleted": u_row["is_deleted"],
                            "must_change_password": u_row["must_change_password"],
                            "grade": tya["grade"] if tya else None,
                            "class_no": tya["class"] if tya else None,
                            "number": None,
                            "position": tya["position"] if tya else None,
                            "teacher_id": tc["teachers_id"] if tc else None,
                            "created_at": datetime(2026, 3, 1),
                        }
                    )
                self._res = rows

        async def fetchone(self):
            return self._res[0] if self._res else None

        async def fetchall(self):
            return list(self._res)

    @asynccontextmanager
    async def fake_op(*_args, **_kwargs):
        yield db_conn, UsersListCursor()

    async def fake_vdb():
        yield db_conn

    monkeypatch.setattr(volunteer_db, "get_db", fake_vdb)
    monkeypatch.setattr(accounts_router, "operation", fake_op)
    monkeypatch.setattr(accounts_router, "throttle", AsyncMock())
    app.dependency_overrides[get_db] = lambda: db_conn
    app.dependency_overrides[get_redis] = lambda: redis_wrapper
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
        ) as client:
            r_login = await client.post(
                "/api/v2/auth/login",
                json={"username": login_id, "password": "TeacherPass123!"},
            )
            assert r_login.status_code == 200, r_login.text
            login_data = r_login.json()["data"]
            assert login_data["user"]["position"] == expected_pos
            assert login_data["user"]["delegated_permissions"] == expected_perms

            r_me = await client.get(
                "/api/v2/auth/me",
                headers={"Authorization": f"Bearer {login_data['access_token']}"},
            )
            assert r_me.status_code == 200, r_me.text
            assert r_me.json()["data"]["position"] == expected_pos
            assert r_me.json()["data"]["delegated_permissions"] == expected_perms

            admin_u = next(u for u in db_state.users if u["id"] == "admin01")
            adm_tok = create_access_token(admin_u["uuid"], login_id="admin01", role="admin")
            r_users = await client.get(
                "/api/v2/admin/users?unmask=true",
                headers={"Authorization": f"Bearer {adm_tok}"},
            )
            assert r_users.status_code == 200, r_users.text
            found = next(it for it in r_users.json()["data"]["items"] if it["uuid"] == user["uuid"])
            assert found["position"] == expected_pos
            assert found["delegated_permissions"] == expected_perms
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize("perm", list(ALL_DELEGATED_PERMISSIONS))
async def test_r6_homeroom_and_assistant_pass_all_delegated_permissions_without_db_rows(
    db_state, db_conn, perm
):
    _add_assistant_homeroom_teacher(db_state)
    dep = require_delegated_permission(perm)

    for login_id in ("homeroom21", "assistant21"):
        user = next(u for u in db_state.users if u["id"] == login_id)
        actor = await _load_actor_from_db(
            db_conn, user["uuid"], jti="jti", iat=1.0, exp=9999999999, token="tok"
        )
        assert await dep(actor=actor) is actor

    normal_user = next(u for u in db_state.users if u["id"] == "normal_t")
    normal_actor = await _load_actor_from_db(
        db_conn, normal_user["uuid"], jti="jti", iat=1.0, exp=9999999999, token="tok"
    )
    with pytest.raises(AppException) as err:
        await dep(actor=normal_actor)
    assert err.value.error_code == ErrorCode.FORBIDDEN


async def test_r6_delegated_routes_and_import_permission_behavior(
    db_state, redis_wrapper
):
    _add_assistant_homeroom_teacher(db_state)

    class ImportCheckCursor(FakeCursor):
        async def execute(self, sql, params=()):
            norm = " ".join(sql.upper().split())
            if "SELECT T.TEACHERS_ID FROM TEACHERS T JOIN TEACHER_YEARLY_ASSIGNMENTS TYA" in norm:
                u_uuid, tid = params
                active_yids = {y["year_id"] for y in db_state.academic_years if y.get("status") == "ACTIVE"}
                matched = any(
                    t["uuid"] == u_uuid
                    and t["teachers_id"] == tid
                    and not t.get("is_deleted")
                    and any(
                        a["teacher_id"] == tid
                        and a["year_id"] in active_yids
                        and a.get("is_active")
                        and a.get("position") in ("정담임", "부담임")
                        for a in db_state.teacher_yearly_assignments
                    )
                    for t in db_state.teachers
                )
                self._results = [{"teachers_id": tid}] if matched else []
                return
            return await super().execute(sql, params)

    class ImportCheckConn(FakeConn):
        def cursor(self, *args, **kwargs):
            return ImportCheckCursor(self)

    db_conn = ImportCheckConn(db_state)

    # require_import_permission 직접 검증
    for login_id in ("homeroom21", "assistant21"):
        u = next(x for x in db_state.users if x["id"] == login_id)
        actor = await _load_actor_from_db(
            db_conn, u["uuid"], jti="j", iat=1.0, exp=9999999999, token="t"
        )
        await volunteer_imports.require_import_permission(db_conn, actor)

    normal_u = next(x for x in db_state.users if x["id"] == "normal_t")
    normal_actor = await _load_actor_from_db(
        db_conn, normal_u["uuid"], jti="j", iat=1.0, exp=9999999999, token="t"
    )
    with pytest.raises(AppException) as err_imp:
        await volunteer_imports.require_import_permission(db_conn, normal_actor)
    assert err_imp.value.error_code == ErrorCode.FORBIDDEN

    # 실제 FastAPI 라우트 HTTP 검증 (BATCH_CONFIRM, COMMITTEE_DELIBERATE, EXCEL_UPLOAD)
    @asynccontextmanager
    async def database():
        yield db_conn

    async def fake_redis():
        yield redis_wrapper

    app.dependency_overrides[get_db] = lambda: db_conn
    app.dependency_overrides[get_redis] = fake_redis
    app.dependency_overrides[get_plan_database] = lambda: database
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
        ) as client:
            normal_tok = create_access_token(normal_u["uuid"], login_id="normal_t", role="teacher")
            assistant_u = next(x for x in db_state.users if x["id"] == "assistant21")
            assistant_tok = create_access_token(assistant_u["uuid"], login_id="assistant21", role="teacher")

            # 1) 일반교사는 delegated permission 라우트에서 모두 403 차단
            r_bc = await client.post(
                "/api/v2/submissions/batch-confirm",
                headers={"Authorization": f"Bearer {normal_tok}"},
                json={"entries": [{"submission_id": 1, "score": 10, "version": 1}]},
            )
            assert r_bc.status_code == 403

            r_cd = await client.post(
                "/api/v2/submissions/committee-deliberate",
                headers={"Authorization": f"Bearer {normal_tok}"},
                json={"submission_ids": [1], "resolution": "PASSED"},
            )
            assert r_cd.status_code == 403

            r_vol_excel = await client.post(
                "/api/v2/volunteer/records/upload-excel",
                headers={"Authorization": f"Bearer {normal_tok}"},
                files={"file": ("vol.xlsx", b"dummy", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
                data={"source_type": "1365"},
            )
            assert r_vol_excel.status_code == 403

            # 성적·출결·실적 일괄 업로드는 일반교사도 접근 가능 (403 아님)
            r_neis_normal = await client.post(
                "/api/v2/attendance/neis/preview",
                headers={"Authorization": f"Bearer {normal_tok}"},
                files={"file": ("att.xlsx", b"dummy", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            )
            assert r_neis_normal.status_code != 403

            r_grade_normal = await client.post(
                "/api/v2/submissions/neis-grade/preview",
                headers={"Authorization": f"Bearer {normal_tok}"},
                files={"file": ("grade.xlsx", b"dummy", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            )
            assert r_grade_normal.status_code != 403

            r_sub_excel_normal = await client.post(
                "/api/v2/submissions/excel",
                headers={"Authorization": f"Bearer {normal_tok}"},
                files={"file": ("sub.xlsx", b"dummy", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
                data={"item_id": "1"},
            )
            assert r_sub_excel_normal.status_code != 403

            # 2) 부담임은 teacher_delegated_permissions 행이 없어도 권한 통과 (403 아님)
            r_bc_ok = await client.post(
                "/api/v2/submissions/batch-confirm",
                headers={"Authorization": f"Bearer {assistant_tok}"},
                json={"entries": [{"submission_id": 999, "score": 10, "version": 1}]},
            )
            assert r_bc_ok.status_code != 403

            r_cd_ok = await client.post(
                "/api/v2/submissions/committee-deliberate",
                headers={"Authorization": f"Bearer {assistant_tok}"},
                json={"submission_ids": [999], "resolution": "PASSED"},
            )
            assert r_cd_ok.status_code != 403

            r_vol_excel_ok = await client.post(
                "/api/v2/volunteer/records/upload-excel",
                headers={"Authorization": f"Bearer {assistant_tok}"},
                files={"file": ("vol.xlsx", b"dummy", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
                data={"source_type": "1365"},
            )
            assert r_vol_excel_ok.status_code != 403
    finally:
        app.dependency_overrides.clear()


async def test_r6_teacher_role_endpoint_rejects_explicit_delegated_permissions(
    db_state, db_conn, redis_wrapper, monkeypatch
):
    admin = next(u for u in db_state.users if u["id"] == "admin01")
    target = next(u for u in db_state.users if u["id"] == "homeroom21")
    token = create_access_token(admin["uuid"], login_id="admin01", role="admin")

    async def fake_vdb():
        yield db_conn

    monkeypatch.setattr(volunteer_db, "get_db", fake_vdb)
    app.dependency_overrides[get_db] = lambda: db_conn
    app.dependency_overrides[get_redis] = lambda: redis_wrapper
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
        ) as client:
            for perms in ([], ["EXCEL_UPLOAD"], ["BATCH_CONFIRM", "COMMITTEE_DELIBERATE"]):
                res = await client.patch(
                    f"/api/v2/admin/users/{target['uuid']}/teacher-role",
                    headers={"Authorization": f"Bearer {token}"},
                    json={
                        "position": "정담임",
                        "grade": 2,
                        "class_no": 1,
                        "delegated_permissions": perms,
                    },
                )
                assert res.status_code == 400, res.text
                assert res.json()["code"] == "VALIDATION_ERROR"
    finally:
        app.dependency_overrides.clear()
