"""
tests/test_part_a_routes.py - Part A 20개 API(+ /health) 통합 엔드포인트 검증.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import UTC
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio

from core.database import get_db, get_redis
from core.security import create_access_token
from main import app


@pytest_asyncio.fixture()
async def api_client(
    db_conn: Any,
    redis_wrapper: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncGenerator[httpx.AsyncClient, None]:
    monkeypatch.setenv("UPLOAD_ROOT", str(tmp_path))
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    from core.config import get_settings

    cfg = get_settings()
    monkeypatch.setattr(cfg, "UPLOAD_ROOT", str(tmp_path))
    monkeypatch.setattr(cfg, "UPLOAD_DIR", str(tmp_path))

    async def _override_db() -> AsyncGenerator[Any, None]:
        yield db_conn

    async def _override_redis() -> AsyncGenerator[Any, None]:
        yield redis_wrapper

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_redis] = _override_redis

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client

    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_health_and_validation_and_headers(api_client: httpx.AsyncClient) -> None:
    r = await api_client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is True and body["data"]["status"] == "UP"
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["X-Frame-Options"] == "DENY"
    assert "X-Request-ID" in r.headers

    # Extra fields -> StrictBaseModel extra="forbid" -> 400 VALIDATION_ERROR
    bad = await api_client.post("/api/v2/auth/login", json={"username": "admin01", "password": "x", "evil": True})
    assert bad.status_code == 400
    assert bad.json()["code"] == "VALIDATION_ERROR"


@pytest.mark.asyncio
async def test_auth_login_refresh_rtr_logout_me(api_client: httpx.AsyncClient) -> None:
    # 1. Invalid password -> 401
    r_bad = await api_client.post("/api/v2/auth/login", json={"username": "student21", "password": "WrongPassword1!"})
    assert r_bad.status_code == 401
    assert r_bad.json()["code"] == "UNAUTHORIZED"

    # 2. Valid login
    r_ok = await api_client.post("/api/v2/auth/login", json={"username": "homeroom21", "password": "TeacherPass123!"})
    assert r_ok.status_code == 200
    data = r_ok.json()["data"]
    assert data["user"]["position"] == "정담임"
    assert data["user"]["delegated_permissions"] == [
        "EXCEL_UPLOAD",
        "BATCH_CONFIRM",
        "COMMITTEE_DELIBERATE",
        "DEMERIT_ALERT_RECEIVER",
    ]
    access = data["access_token"]
    refresh = data["refresh_token"]

    # 3. GET /me
    r_me = await api_client.get("/api/v2/auth/me", headers={"Authorization": f"Bearer {access}"})
    assert r_me.status_code == 200
    assert r_me.json()["data"]["grade"] == 2 and r_me.json()["data"]["class_no"] == 1

    # 4. RTR /refresh
    r_ref = await api_client.post("/api/v2/auth/refresh", json={"refresh_token": refresh})
    assert r_ref.status_code == 200
    new_access = r_ref.json()["data"]["access_token"]
    assert new_access
    assert r_ref.json()["data"]["refresh_token"] != refresh

    # 5. Reusing old refresh -> 401 TOKEN_REVOKED + invalidates new_access too
    r_reuse = await api_client.post("/api/v2/auth/refresh", json={"refresh_token": refresh})
    assert r_reuse.status_code == 401
    assert r_reuse.json()["code"] == "TOKEN_REVOKED"

    # 6. Login fresh and logout -> JTI blacklisted
    r_ok2 = await api_client.post("/api/v2/auth/login", json={"username": "student21", "password": "StudentPass123!"})
    s_access = r_ok2.json()["data"]["access_token"]
    r_out = await api_client.post("/api/v2/auth/logout", headers={"Authorization": f"Bearer {s_access}"})
    assert r_out.status_code == 200
    r_after = await api_client.get("/api/v2/codebook", headers={"Authorization": f"Bearer {s_access}"})
    assert r_after.status_code == 401


@pytest.mark.asyncio
async def test_otp_forgot_password_email_and_password_change(
    api_client: httpx.AsyncClient,
    raw_redis: Any,
) -> None:
    # Send OTP + cooldown
    r_send = await api_client.post(
        "/api/v2/auth/send-otp",
        json={"email": "student21@bssm.hs.kr", "purpose": "forgot_password"},
    )
    assert r_send.status_code == 200
    r_cool = await api_client.post(
        "/api/v2/auth/send-otp",
        json={"email": "student21@bssm.hs.kr", "purpose": "forgot_password"},
    )
    assert r_cool.status_code == 400
    assert r_cool.json()["code"] == "EMAIL_COOLDOWN_ACTIVE"

    otp_code = await raw_redis.get("otp:forgot_password:student21@bssm.hs.kr")
    assert otp_code is not None and len(otp_code) == 6

    r_ver = await api_client.post(
        "/api/v2/auth/verify-otp",
        json={"email": "student21@bssm.hs.kr", "code": otp_code, "purpose": "forgot_password"},
    )
    assert r_ver.status_code == 200
    reset_token = r_ver.json()["data"]["reset_token"]

    r_fp = await api_client.post(
        "/api/v2/auth/forgot-password",
        json={"email": "student21@bssm.hs.kr", "reset_token": reset_token, "new_password": "NewStudentPass9!"},
    )
    assert r_fp.status_code == 200

    # Reusing reset_token blocked
    r_fp_again = await api_client.post(
        "/api/v2/auth/forgot-password",
        json={"email": "student21@bssm.hs.kr", "reset_token": reset_token, "new_password": "NewStudentPass8!"},
    )
    assert r_fp_again.status_code == 401

    # Login with new password -> change password
    r_l = await api_client.post("/api/v2/auth/login", json={"username": "student21", "password": "NewStudentPass9!"})
    assert r_l.status_code == 200
    tok = r_l.json()["data"]["access_token"]

    r_pw = await api_client.patch(
        "/api/v2/auth/password",
        headers={"Authorization": f"Bearer {tok}"},
        json={"current_password": "NewStudentPass9!", "new_password": "NewStudentPass7!"},
    )
    assert r_pw.status_code == 200

    # Relogin & change email with OTP
    r_l2 = await api_client.post("/api/v2/auth/login", json={"username": "student21", "password": "NewStudentPass7!"})
    tok2 = r_l2.json()["data"]["access_token"]
    stu_uuid = r_l2.json()["data"]["user"]["uuid"]
    r_send_em = await api_client.post(
        "/api/v2/auth/send-otp",
        headers={"Authorization": f"Bearer {tok2}"},
        json={"email": "student21_new@bssm.hs.kr", "purpose": "email_change"},
    )
    assert r_send_em.status_code == 200
    em_otp = await raw_redis.get(f"otp:email_change:{stu_uuid}:student21_new@bssm.hs.kr")
    r_ver_em = await api_client.post(
        "/api/v2/auth/verify-otp",
        headers={"Authorization": f"Bearer {tok2}"},
        json={"email": "student21_new@bssm.hs.kr", "code": em_otp, "purpose": "email_change"},
    )
    em_token = r_ver_em.json()["data"]["reset_token"]
    r_chg_em = await api_client.patch(
        "/api/v2/auth/email",
        headers={"Authorization": f"Bearer {tok2}"},
        json={
            "new_email": "student21_new@bssm.hs.kr",
            "password": "NewStudentPass7!",
            "email_change_token": em_token,
        },
    )
    assert r_chg_em.status_code == 200


@pytest.mark.asyncio
async def test_register_single_transaction_and_bug9_rollback(
    api_client: httpx.AsyncClient,
    db_state: Any,
    raw_redis: Any,
) -> None:
    async def _issue_register_token(target_email: str) -> str:
        await raw_redis.delete(f"otp_cooldown:register:{target_email}")
        r_send = await api_client.post(
            "/api/v2/auth/send-otp",
            json={"email": target_email, "purpose": "register"},
        )
        assert r_send.status_code == 200
        otp_code = await raw_redis.get(f"otp:register:{target_email}")
        assert otp_code is not None
        r_ver = await api_client.post(
            "/api/v2/auth/verify-otp",
            json={"email": target_email, "code": otp_code, "purpose": "register"},
        )
        assert r_ver.status_code == 200
        return str(r_ver.json()["data"]["reset_token"])

    # 0. Missing register_token or client-injected grade/class_no -> 400 VALIDATION_ERROR
    r_missing_tok = await api_client.post(
        "/api/v2/auth/register",
        json={
            "invitation_code": "STU-07EA-VALID1",
            "id": "newstu00",
            "password": "ValidUserPass1!",
            "name": "누락자",
            "email": "newstu00@bssm.hs.kr",
        },
    )
    assert r_missing_tok.status_code == 400
    assert r_missing_tok.json()["code"] == "VALIDATION_ERROR"

    r_inject_cls = await api_client.post(
        "/api/v2/auth/register",
        json={
            "invitation_code": "STU-07EA-VALID1",
            "id": "newstu00",
            "password": "ValidUserPass1!",
            "name": "주입자",
            "email": "newstu00@bssm.hs.kr",
            "register_token": "dummy-token",
            "grade": 2,
            "class_no": 1,
        },
    )
    assert r_inject_cls.status_code == 400
    assert r_inject_cls.json()["code"] == "VALIDATION_ERROR"

    # 1. Expired invitation -> 404
    tok0 = await _issue_register_token("newstu00@bssm.hs.kr")
    r_exp = await api_client.post(
        "/api/v2/auth/register",
        json={
            "invitation_code": "STU-07EA-EXPIRE",
            "id": "newstu00",
            "password": "ValidUserPass1!",
            "name": "만료자",
            "email": "newstu00@bssm.hs.kr",
            "register_token": tok0,
            "terms_agreed": True,
            "terms_version": "2026-12-21",
            "privacy_agreed": True,
            "privacy_version": "2026-12-21",
        },
    )
    assert r_exp.status_code == 404

    # 2. Bug 9 simulated failure on student_academic_records -> full rollback (no orphan user/student/used invite)
    tok1_fail = await _issue_register_token("newstu01@bssm.hs.kr")
    db_state.fail_on_academic_record_insert = True
    r_fail = await api_client.post(
        "/api/v2/auth/register",
        json={
            "invitation_code": "STU-07EA-VALID1",
            "id": "newstu01",
            "password": "ValidUserPass1!",
            "name": "신규생",
            "email": "newstu01@bssm.hs.kr",
            "register_token": tok1_fail,
            "terms_agreed": True,
            "terms_version": "2026-12-21",
            "privacy_agreed": True,
            "privacy_version": "2026-12-21",
        },
    )
    assert r_fail.status_code == 500
    assert not any(u["id"] == "newstu01" for u in db_state.users)
    assert db_state.user_policy_consents == []
    assert db_state.invitations[0]["is_used"] is False and db_state.invitations[0]["used_count"] == 0

    # Reusing consumed register_token -> 401
    db_state.fail_on_academic_record_insert = False
    r_reuse_tok = await api_client.post(
        "/api/v2/auth/register",
        json={
            "invitation_code": "STU-07EA-VALID1",
            "id": "newstu01",
            "password": "ValidUserPass1!",
            "name": "신규생",
            "email": "newstu01@bssm.hs.kr",
            "register_token": tok1_fail,
            "terms_agreed": True,
            "terms_version": "2026-12-21",
            "privacy_agreed": True,
            "privacy_version": "2026-12-21",
        },
    )
    assert r_reuse_tok.status_code == 401

    # 3. Valid single-transaction register succeeds cleanly with server-controlled unassigned record (0, 0, 0)
    tok1_ok = await _issue_register_token("newstu01@bssm.hs.kr")
    r_ok = await api_client.post(
        "/api/v2/auth/register",
        json={
            "invitation_code": "STU-07EA-VALID1",
            "id": "newstu01",
            "password": "ValidUserPass1!",
            "name": "신규생",
            "email": "newstu01@bssm.hs.kr",
            "register_token": tok1_ok,
            "terms_agreed": True,
            "terms_version": "2026-12-21",
            "privacy_agreed": True,
            "privacy_version": "2026-12-21",
        },
    )
    assert r_ok.status_code == 201
    assert db_state.invitations[0]["is_used"] is True
    created_user = next(u for u in db_state.users if u["id"] == "newstu01")
    consents = [c for c in db_state.user_policy_consents if c["user_uuid"] == created_user["uuid"]]
    assert {(c["policy_type"], c["policy_version"]) for c in consents} == {
        ("TERMS", "2026-12-21"),
        ("PRIVACY", "2026-12-21"),
    }
    created_stu = next(s for s in db_state.students if s["email"] == "newstu01@bssm.hs.kr")
    created_rec = next(r for r in db_state.student_academic_records if r["student_id"] == created_stu["student_id"])
    assert (created_rec["grade"], created_rec["class"], created_rec["number"]) == (0, 0, 0)

    # 4. target_year=None invitation succeeds without 500 crash
    from datetime import datetime, timedelta

    db_state.invitations.append(
        {
            "invitation_id": 3,
            "code": "STU-NULL-YEAR1",
            "role": 0,
            "target_year": None,
            "max_uses": 1,
            "used_count": 0,
            "is_used": False,
            "expires_at": datetime.now(UTC) + timedelta(days=7),
            "revoked_at": None,
        }
    )
    tok2 = await _issue_register_token("newstu02@bssm.hs.kr")
    r_null_yr = await api_client.post(
        "/api/v2/auth/register",
        json={
            "invitation_code": "STU-NULL-YEAR1",
            "id": "newstu02",
            "password": "ValidUserPass1!",
            "name": "무연도",
            "email": "newstu02@bssm.hs.kr",
            "register_token": tok2,
            "terms_agreed": True,
            "terms_version": "2026-12-21",
            "privacy_agreed": True,
            "privacy_version": "2026-12-21",
        },
    )
    assert r_null_yr.status_code == 201

    # 5. Register IP rate limit (>10/min) -> 429 RATE_LIMIT_EXCEEDED
    rate_limited = None
    for idx in range(12):
        resp = await api_client.post(
            "/api/v2/auth/register",
            json={
                "invitation_code": "STU-07EA-VALID1",
                "id": f"rluser{idx}",
                "password": "ValidUserPass1!",
                "name": "제한자",
                "email": f"rluser{idx}@bssm.hs.kr",
                "register_token": "invalid-tok",
                "terms_agreed": True,
                "terms_version": "2026-12-21",
                "privacy_agreed": True,
                "privacy_version": "2026-12-21",
            },
        )
        if resp.status_code == 429:
            rate_limited = resp
            break
    assert rate_limited is not None
    assert rate_limited.json()["code"] == "RATE_LIMIT_EXCEEDED"


@pytest.mark.asyncio
async def test_admin_reset_password_and_must_change_guard(api_client: httpx.AsyncClient) -> None:
    r_adm = await api_client.post("/api/v2/auth/login", json={"username": "admin01", "password": "AdminPass123!"})
    adm_tok = r_adm.json()["data"]["access_token"]

    stu_uuid = "44444444-4444-4444-4444-444444444444"
    r_rst = await api_client.post(
        f"/api/v2/admin/users/{stu_uuid}/reset-password",
        headers={"Authorization": f"Bearer {adm_tok}"},
    )
    assert r_rst.status_code == 200
    temp_pw = r_rst.json()["data"]["temp_password"]
    assert r_rst.json()["data"]["must_change_password"] is True

    # Student logs in with temp password
    r_s = await api_client.post("/api/v2/auth/login", json={"username": "student22", "password": temp_pw})
    s_tok = r_s.json()["data"]["access_token"]

    # Whitelisted /me works, /codebook blocked with 403 MUST_CHANGE_PASSWORD
    assert (await api_client.get("/api/v2/auth/me", headers={"Authorization": f"Bearer {s_tok}"})).status_code == 200
    r_blk = await api_client.get("/api/v2/codebook", headers={"Authorization": f"Bearer {s_tok}"})
    assert r_blk.status_code == 403 and r_blk.json()["code"] == "MUST_CHANGE_PASSWORD"

    # Force change password unlocks /codebook
    r_fc = await api_client.patch(
        "/api/v2/auth/force-change-password",
        headers={"Authorization": f"Bearer {s_tok}"},
        json={"current_password": temp_pw, "new_password": "CleanNewPass123!"},
    )
    assert r_fc.status_code == 200
    clean_tok = r_fc.json()["data"]["access_token"]
    assert (await api_client.get("/api/v2/codebook", headers={"Authorization": f"Bearer {clean_tok}"})).status_code == 200


@pytest.mark.asyncio
async def test_uploads_ticket_stream_codebook_audit_gc_purge_notifications(
    api_client: httpx.AsyncClient,
    db_state: Any,
    raw_redis: Any,
) -> None:
    stu_tok = (
        await api_client.post("/api/v2/auth/login", json={"username": "student21", "password": "StudentPass123!"})
    ).json()["data"]["access_token"]
    hr_tok = (
        await api_client.post("/api/v2/auth/login", json={"username": "homeroom21", "password": "TeacherPass123!"})
    ).json()["data"]["access_token"]
    adm_tok = (
        await api_client.post("/api/v2/auth/login", json={"username": "admin01", "password": "AdminPass123!"})
    ).json()["data"]["access_token"]

    # 1. Upload valid PDF as student21 (system 카테고리는 403 차단)
    r_up_forbid = await api_client.post(
        "/api/v2/uploads",
        headers={"Authorization": f"Bearer {stu_tok}"},
        files={"file": ("evidence.pdf", b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n", "application/pdf")},
        data={"category": "system"},
    )
    assert r_up_forbid.status_code == 403
    assert r_up_forbid.json()["code"] == "FORBIDDEN"

    r_up = await api_client.post(
        "/api/v2/uploads",
        headers={"Authorization": f"Bearer {stu_tok}"},
        files={"file": ("evidence.pdf", b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n", "application/pdf")},
        data={"category": "submissions"},
    )
    assert r_up.status_code == 201
    rel_path = r_up.json()["data"]["file_path"]

    # Bind to student 101 submission (student 102 is class 2-2)
    db_state.submissions.append(
        {
            "submission_id": 901,
            "student_id": 101,
            "item_id": 1,
            "activity_year_id": 1,
            "status_code": 1,
            "granted_score": None,
            "reviewer_id": None,
            "registered_by_uuid": None,
            "data_source": "STUDENT_SUBMISSION",
            "approval_stage": "SUBMITTED",
            "file_path": rel_path,
            "version": 1,
            "is_deleted": False,
        }
    )

    # Homeroom 2-1 can issue ticket; student22 (class 2-2) forbidden
    stu22_tok = create_access_token("44444444-4444-4444-4444-444444444444", login_id="student22", role="student")
    r_idor = await api_client.post(
        "/api/v2/uploads/ticket",
        headers={"Authorization": f"Bearer {stu22_tok}"},
        json={"file_path": rel_path},
    )
    assert r_idor.status_code == 403

    r_tick = await api_client.post(
        "/api/v2/uploads/ticket",
        headers={"Authorization": f"Bearer {hr_tok}"},
        json={"file_path": rel_path},
    )
    assert r_tick.status_code == 200
    ticket = r_tick.json()["data"]["ticket"]

    # Download once -> 200 PDF bytes; download twice -> 401 INVALID_DOWNLOAD_TICKET
    r_dl1 = await api_client.get(f"/api/v2/uploads/{rel_path}?ticket={ticket}")
    assert r_dl1.status_code == 200 and r_dl1.content.startswith(b"%PDF-1.7")
    r_dl2 = await api_client.get(f"/api/v2/uploads/{rel_path}?ticket={ticket}")
    assert r_dl2.status_code == 401 and r_dl2.json()["code"] == "INVALID_DOWNLOAD_TICKET"

    # Codebook (no department/subject/legacy positions)
    r_cb = await api_client.get("/api/v2/codebook", headers={"Authorization": f"Bearer {hr_tok}"})
    assert r_cb.status_code == 200
    cb = r_cb.json()["data"]
    assert cb["positions"] == ["정담임", "부담임", "일반교사"]
    assert "departments" not in cb

    # Audit logs, GC, Purge, Unread notifications, Fail-Closed Redis 503
    r_aud = await api_client.get("/api/v2/admin/audit-logs?action_type=LOGIN", headers={"Authorization": f"Bearer {adm_tok}"})
    assert r_aud.status_code == 200 and r_aud.json()["metadata"]["total_elements"] >= 1

    r_gc = await api_client.post(
        "/api/v2/admin/storage/gc",
        headers={"Authorization": f"Bearer {adm_tok}"},
        json={"dry_run": True},
    )
    assert r_gc.status_code == 200

    r_prg = await api_client.post(
        "/api/v2/admin/system/purge",
        headers={"Authorization": f"Bearer {adm_tok}"},
        json={"retention_days": 730, "dry_run": True},
    )
    assert r_prg.status_code == 200

    r_cnt = await api_client.get("/api/v2/notifications/unread-count", headers={"Authorization": f"Bearer {stu_tok}"})
    assert r_cnt.status_code == 200 and r_cnt.json()["data"]["unread_count"] == 1

    # Fail-Closed 503 check on live route when Redis fails
    raw_redis.fail_with = ConnectionError("Redis outage")
    r_503 = await api_client.get("/api/v2/codebook", headers={"Authorization": f"Bearer {hr_tok}"})
    assert r_503.status_code == 503 and r_503.json()["code"] == "SERVICE_UNAVAILABLE"
