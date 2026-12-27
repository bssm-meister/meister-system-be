"""
tests/test_security_part_a_patches.py - Part A 및 Core 보안 취약점 1~8번 패치 회귀 테스트.
"""

from __future__ import annotations

import asyncio
import io
import stat
import zipfile
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import httpx
import openpyxl
import pytest
import pytest_asyncio
from fastapi import Request

from core.authorization import authenticate_bearer_token
from core.config import get_settings, reload_settings, reset_settings_cache
from core.database import get_db, get_redis
from core.exceptions import AppException, ErrorCode
from core.middleware import SecurityHeadersMiddleware, _is_https_request
from core.security import (
    _LUA_OTP_ATTEMPT,
    create_access_token,
    get_client_ip,
    is_trusted_proxy,
    revoke_all_user_tokens,
    verify_and_track_otp_attempt,
)
from core.security_utils import (
    DEFAULT_MAX_XLSX_UNCOMPRESSED_BYTES,
    DEFAULT_MAX_XLSX_XML_ENTRY_BYTES,
    DEFAULT_MAX_ZIP_UNCOMPRESSED_BYTES,
    safe_http_request,
    validate_external_url,
    validate_external_url_async,
    validate_xlsx_workbook_limits,
    validate_zip_bomb,
)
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


def _make_req_raw(client_host: str, raw_headers: list[tuple[str, str]], scheme: str = "http") -> Request:
    scope = {
        "type": "http",
        "scheme": scheme,
        "method": "GET",
        "path": "/health",
        "client": (client_host, 12345),
        "headers": [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in raw_headers],
    }
    return Request(scope)


# ==============================================================================
# 1. token_exempt:{jti} 전역 세션 폐기 우회 차단
# ==============================================================================


@pytest.mark.security
@pytest.mark.asyncio
async def test_patch1_force_change_password_token_not_exempt_from_subsequent_revocation(
    api_client: httpx.AsyncClient,
    db_conn: Any,
    db_state: Any,
    raw_redis: Any,
    redis_wrapper: Any,
) -> None:
    stu_u = next(u for u in db_state.users if u["id"] == "student21")
    stu_u["must_change_password"] = True

    r_login = await api_client.post("/api/v2/auth/login", json={"username": "student21", "password": "StudentPass123!"})
    assert r_login.status_code == 200
    old_tok = r_login.json()["data"]["access_token"]

    r_fc = await api_client.patch(
        "/api/v2/auth/force-change-password",
        headers={"Authorization": f"Bearer {old_tok}"},
        json={"current_password": "StudentPass123!", "new_password": "StrongPass2026!"},
    )
    assert r_fc.status_code == 200
    new_tok = r_fc.json()["data"]["access_token"]

    # force_change_password가 token_exempt 키를 생성하지 않았는지 확인
    exempt_keys = [k async for k in raw_redis.scan_iter(match="token_exempt:*")]
    assert exempt_keys == []

    # 신규 토큰은 즉시 정상 사용 가능
    assert (await api_client.get("/api/v2/codebook", headers={"Authorization": f"Bearer {new_tok}"})).status_code == 200

    # 이후 관리자의 비밀번호 초기화 발생 시 신규 토큰도 즉시 무효화되어야 함
    r_adm = await api_client.post("/api/v2/auth/login", json={"username": "admin01", "password": "AdminPass123!"})
    adm_tok = r_adm.json()["data"]["access_token"]
    r_rst = await api_client.post(
        f"/api/v2/admin/users/{stu_u['uuid']}/reset-password",
        headers={"Authorization": f"Bearer {adm_tok}"},
    )
    assert r_rst.status_code == 200

    r_after = await api_client.get("/api/v2/codebook", headers={"Authorization": f"Bearer {new_tok}"})
    assert r_after.status_code == 401
    assert r_after.json()["code"] == "TOKEN_REVOKED"

    # 직접 exempt_jti를 지정한 경우에도 해당 시점(T1) 폐기만 면제하고, 이후 폐기(T2 > T1)는 차단해야 함
    jti_exempt = "jti-exempt-window-test"
    tok_t0 = create_access_token(stu_u["uuid"], login_id=stu_u["id"], role="student", jti=jti_exempt)
    stu_u["must_change_password"] = False
    await asyncio.sleep(0.002)
    await revoke_all_user_tokens(redis_wrapper, stu_u["uuid"], exempt_jti=jti_exempt)

    stored_exempt = await raw_redis.get(f"token_exempt:{jti_exempt}")
    assert stored_exempt is not None and stored_exempt != "1"
    actor = await authenticate_bearer_token(token=tok_t0, conn=db_conn, redis=redis_wrapper)
    assert actor.uuid == stu_u["uuid"]

    # 이후 새로운 전역 폐기(T2 > T1)가 발생하면 기존 exempt 토큰도 반드시 차단
    await asyncio.sleep(0.002)
    await revoke_all_user_tokens(redis_wrapper, stu_u["uuid"])
    with pytest.raises(AppException) as exc_t2:
        await authenticate_bearer_token(token=tok_t0, conn=db_conn, redis=redis_wrapper)
    assert exc_t2.value.error_code == ErrorCode.TOKEN_REVOKED

    # 레거시 "1", 비정상 문자열, 비유한 float("inf"/"nan")가 token_exempt에 남아 있어도 Fail-Closed 차단
    for bad_exempt in ("1", "not-a-timestamp", "", "inf", "+inf", "nan"):
        await raw_redis.setex(f"token_exempt:{jti_exempt}", 60, bad_exempt)
        with pytest.raises(AppException) as exc_legacy:
            await authenticate_bearer_token(token=tok_t0, conn=db_conn, redis=redis_wrapper)
        assert exc_legacy.value.error_code == ErrorCode.TOKEN_REVOKED

    # user_token_revoked_at 손상 값(비숫자/비유한)도 500 대신 Fail-Closed TOKEN_REVOKED 차단
    for bad_revoked in ("corrupted", "nan", "inf"):
        await raw_redis.setex(f"user_token_revoked_at:{stu_u['uuid']}", 60, bad_revoked)
        with pytest.raises(AppException) as exc_bad_rev:
            await authenticate_bearer_token(token=tok_t0, conn=db_conn, redis=redis_wrapper)
        assert exc_bad_rev.value.error_code == ErrorCode.TOKEN_REVOKED


# ==============================================================================
# 2. send-otp 비인증 교차-목적 일일 쿼터 고갈 DoS 차단
# ==============================================================================


@pytest.mark.security
@pytest.mark.asyncio
async def test_patch2_send_otp_daily_quota_scoped_and_after_auth_and_cooldown(
    api_client: httpx.AsyncClient,
    raw_redis: Any,
) -> None:
    target_email = "student21@bssm.hs.kr"

    # 1) 비인증 email_change 요청은 401로 차단되며 otp_daily / otp_cooldown을 소비하지 않음
    for _ in range(5):
        r_unauth = await api_client.post(
            "/api/v2/auth/send-otp",
            json={"email": target_email, "purpose": "email_change"},
        )
        assert r_unauth.status_code == 401
    assert [k async for k in raw_redis.scan_iter(match="otp_daily:*")] == []
    assert [k async for k in raw_redis.scan_iter(match="otp_cooldown:*")] == []

    # 2) 쿨다운 중 반복 요청은 400 EMAIL_COOLDOWN_ACTIVE이며 otp_daily 카운터를 증가시키지 않음
    await raw_redis.delete("rate_limit:otp:127.0.0.1")
    r_first = await api_client.post(
        "/api/v2/auth/send-otp",
        json={"email": target_email, "purpose": "register"},
    )
    assert r_first.status_code == 200
    assert await raw_redis.get(f"otp_daily:register:{target_email}") == "1"

    for _ in range(5):
        r_cool = await api_client.post(
            "/api/v2/auth/send-otp",
            json={"email": target_email, "purpose": "register"},
        )
        assert r_cool.status_code == 400
        assert r_cool.json()["code"] == "EMAIL_COOLDOWN_ACTIVE"
    assert await raw_redis.get(f"otp_daily:register:{target_email}") == "1"

    # 3) register 일일 쿼터(20회) 소진 시 429 반환 + 선점한 cooldown 해제, 단 forgot_password / email_change는 영향 없음
    await raw_redis.delete(f"otp_cooldown:register:{target_email}", "rate_limit:otp:127.0.0.1")
    await raw_redis.setex(f"otp_daily:register:{target_email}", 86400, "20")

    r_over = await api_client.post(
        "/api/v2/auth/send-otp",
        json={"email": target_email, "purpose": "register"},
    )
    assert r_over.status_code == 429
    assert await raw_redis.get(f"otp_cooldown:register:{target_email}") is None

    # 동일 이메일에 대한 forgot_password는 여전히 정상 발급 가능
    r_fp = await api_client.post(
        "/api/v2/auth/send-otp",
        json={"email": target_email, "purpose": "forgot_password"},
    )
    assert r_fp.status_code == 200
    assert await raw_redis.get(f"otp_daily:forgot_password:{target_email}") == "1"

    # 인증된 사용자의 email_change 역시 actor.uuid별로 격리되어 정상 발급 가능
    r_login = await api_client.post("/api/v2/auth/login", json={"username": "student21", "password": "StudentPass123!"})
    tok = r_login.json()["data"]["access_token"]
    stu_uuid = r_login.json()["data"]["user"]["uuid"]
    r_em = await api_client.post(
        "/api/v2/auth/send-otp",
        headers={"Authorization": f"Bearer {tok}"},
        json={"email": target_email, "purpose": "email_change"},
    )
    assert r_em.status_code == 200
    assert await raw_redis.get(f"otp_daily:email_change:{stu_uuid}:{target_email}") == "1"


# ==============================================================================
# 3. verify_and_track_otp_attempt Lua 원자적 비교·삭제(TOCTOU 제거)
# ==============================================================================


@pytest.mark.security
@pytest.mark.asyncio
async def test_patch3_otp_verification_is_single_atomic_lua_and_prevents_concurrent_reuse(
    raw_redis: Any,
    redis_wrapper: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Lua 스크립트 자체가 비교 후 DEL을 수행하고, Python 측 별도 delete 왕복이 없어야 함
    assert "redis.call('DEL', KEYS[1], KEYS[2])" in _LUA_OTP_ATTEMPT
    assert "'MATCH'" in _LUA_OTP_ATTEMPT

    delete_calls = 0
    orig_delete = raw_redis.delete

    async def _spy_delete(*keys: str) -> int:
        nonlocal delete_calls
        delete_calls += 1
        return await orig_delete(*keys)

    # raw_redis.eval 내부의 self.delete는 Lua 내부 삭제 모사이므로 redis_wrapper.delete만 감시
    monkeypatch.setattr(redis_wrapper, "delete", _spy_delete)

    await raw_redis.setex("otp:race:u1", 300, "246810")

    async def _attempt(code: str) -> str:
        try:
            await verify_and_track_otp_attempt(redis_wrapper, "otp:race:u1", "otp:att:u1", code, max_attempts=5)
            return "OK"
        except AppException as exc:
            return exc.error_code.value

    results = await asyncio.gather(*[_attempt(" 246810 ") for _ in range(10)])
    assert results.count("OK") == 1
    assert results.count(ErrorCode.INVALID_OTP_CODE.value) == 9
    assert delete_calls == 0
    assert await raw_redis.get("otp:race:u1") is None
    assert await raw_redis.get("otp:att:u1") is None

    # 5회차에 정답 입력 시 성공 및 즉시 삭제, 빈 코드/길이 불일치 거부
    await raw_redis.setex("otp:edge:u2", 300, "135790")
    for wrong in ("", "13579", "1357901", "999999"):
        with pytest.raises(AppException) as exc_w:
            await verify_and_track_otp_attempt(redis_wrapper, "otp:edge:u2", "otp:att:u2", wrong, max_attempts=5)
        assert exc_w.value.error_code == ErrorCode.INVALID_OTP_CODE
    await verify_and_track_otp_attempt(redis_wrapper, "otp:edge:u2", "otp:att:u2", "135790", max_attempts=5)
    assert await raw_redis.get("otp:edge:u2") is None
    assert await raw_redis.get("otp:att:u2") is None


# ==============================================================================
# 4. purge 엔드포인트 Critical 감사 로그 트랜잭션 내부화 (Fail-Closed 롤백)
# ==============================================================================


@pytest.mark.security
@pytest.mark.asyncio
async def test_patch4_purge_endpoints_rollback_db_and_skip_file_delete_on_audit_failure(
    api_client: httpx.AsyncClient,
    db_state: Any,
    raw_redis: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    r_adm = await api_client.post("/api/v2/auth/login", json={"username": "admin01", "password": "AdminPass123!"})
    adm_tok = r_adm.json()["data"]["access_token"]

    exp_uuid = "77777777-7777-7777-7777-777777777777"
    rel_file = "submissions/2020/01/keep_on_rollback.pdf"
    disk_file = tmp_path / rel_file
    disk_file.parent.mkdir(parents=True, exist_ok=True)
    disk_file.write_bytes(b"%PDF-1.7\nkeep")

    db_state.users.append(
        {
            "uuid": exp_uuid,
            "id": "expired_rollback_stu",
            "password": "hash",
            "email": "rollback777@bssm.hs.kr",
            "role": 0,
            "must_change_password": False,
            "is_deleted": False,
        }
    )
    db_state.students.append(
        {
            "student_id": 777,
            "uuid": exp_uuid,
            "student_uid": "S2020-777",
            "admission_year": 2020,
            "name": "롤백대상생",
            "email": "rollback777@bssm.hs.kr",
            "enrollment_status": "GRADUATED",
            "retention_until": "2020-01-01",
            "is_deleted": False,
        }
    )
    db_state.submissions.append(
        {
            "submission_id": 777,
            "student_id": 777,
            "file_path": f"/uploads/{rel_file}",
            "is_deleted": True,
        }
    )

    from routers import system as system_mod

    orig_record_audit = system_mod.record_audit_log

    async def _fail_audit(*args: Any, **kwargs: Any) -> None:
        raise AppException(ErrorCode.INTERNAL_SERVER_ERROR, "감사 로그 기록에 실패하여 보안상 요청을 중단했습니다.")

    monkeypatch.setattr(system_mod, "record_audit_log", _fail_audit)

    # 1) /admin/system/purge 실패 시 DB 롤백, 파일 보존, Redis 세션 미폐기
    r_sys = await api_client.post(
        "/api/v2/admin/system/purge",
        headers={"Authorization": f"Bearer {adm_tok}"},
        json={"retention_days": 730, "target": "all", "dry_run": False},
    )
    assert r_sys.status_code == 500
    assert next(s for s in db_state.students if s["student_id"] == 777)["name"] == "롤백대상생"
    assert any(sub["submission_id"] == 777 for sub in db_state.submissions)
    assert disk_file.exists()
    assert await raw_redis.get(f"user_token_revoked_at:{exp_uuid}") is None

    # 2) /admin/graduates/purge 실패 시 DB 롤백, 파일 보존, Redis 세션 미폐기
    r_grad = await api_client.post(
        "/api/v2/admin/graduates/purge",
        headers={"Authorization": f"Bearer {adm_tok}"},
        json={"dry_run": False},
    )
    assert r_grad.status_code == 500
    assert next(s for s in db_state.students if s["student_id"] == 777)["name"] == "롤백대상생"
    assert disk_file.exists()
    assert await raw_redis.get(f"user_token_revoked_at:{exp_uuid}") is None

    # 3) 감사 로그 복구 후 정상 파기 시 감사 로그 기록 + DB 파기 + 파일 삭제 + 세션 폐기 완료
    monkeypatch.setattr(system_mod, "record_audit_log", orig_record_audit)
    r_ok = await api_client.post(
        "/api/v2/admin/graduates/purge",
        headers={"Authorization": f"Bearer {adm_tok}"},
        json={"dry_run": False},
    )
    assert r_ok.status_code == 200
    assert next(s for s in db_state.students if s["student_id"] == 777)["is_deleted"] is True
    assert not disk_file.exists()
    assert await raw_redis.get(f"user_token_revoked_at:{exp_uuid}") is not None
    assert any(log["action_type"] == "PII_PURGE" for log in db_state.system_audit_logs)

    # 4) /admin/system/purge 정상 실행 시 감사 로그에 오해 소지 있는 사전 deleted_files=0 대신 planned_files 기록 확인
    import json as _json

    r_sys_ok = await api_client.post(
        "/api/v2/admin/system/purge",
        headers={"Authorization": f"Bearer {adm_tok}"},
        json={"retention_days": 730, "target": "soft_deleted", "dry_run": False},
    )
    assert r_sys_ok.status_code == 200
    sys_logs = [log for log in db_state.system_audit_logs if log["action_type"] == "SYSTEM_PURGE"]
    assert sys_logs
    last_details = sys_logs[-1]["details"]
    if isinstance(last_details, str):
        last_details = _json.loads(last_details)
    assert "planned_files" in last_details
    assert "deleted_files" not in last_details


# ==============================================================================
# 5. 다중 X-Forwarded-For / X-Forwarded-Proto 스푸핑 차단 및 IPv6 프록시 정규화 비교
# ==============================================================================


@pytest.mark.security
@pytest.mark.asyncio
async def test_patch5_multi_xff_xfp_spoofing_and_ipv6_trusted_proxy() -> None:
    # 1) 다중 X-Forwarded-For 헤더 결합 후 우측 끝 비신뢰 IP 채택 + 우측 비정상 홉 시 좌측 스푸핑 차단
    req_multi_xff = _make_req_raw(
        "127.0.0.1",
        [
            ("X-Forwarded-For", "1.2.3.4"),
            ("X-Forwarded-For", "203.0.113.88, 127.0.0.1"),
        ],
    )
    assert get_client_ip(req_multi_xff) == "203.0.113.88"

    req_trailing_invalid = _make_req_raw(
        "127.0.0.1",
        [
            ("X-Forwarded-For", "1.2.3.4"),
            ("X-Forwarded-For", "unknown"),
        ],
    )
    assert get_client_ip(req_trailing_invalid) == "127.0.0.1"

    # 2) IPv6 비정규 표기 및 IPv4-mapped IPv6 프록시/Cloudflare 대역 비교
    assert is_trusted_proxy("0:0:0:0:0:0:0:1") is True
    assert is_trusted_proxy("::ffff:127.0.0.1") is True
    reload_settings(
        {
            "ENVIRONMENT": "development",
            "TRUSTED_PROXIES": "2001:db8::1,10.0.0.0/24",
            "TRUST_CLOUDFLARE_HEADERS": "true",
        }
    )
    try:
        assert is_trusted_proxy("2001:0DB8:0000:0000::0001") is True
        assert is_trusted_proxy("::ffff:10.0.0.42") is True
        assert is_trusted_proxy("2001:db8::2") is False
        req_cf_v4mapped = _make_req_raw(
            "::ffff:10.0.0.42",
            [
                ("X-Forwarded-For", "::ffff:173.245.48.10"),
                ("CF-Connecting-IP", "198.51.100.77"),
            ],
        )
        assert get_client_ip(req_cf_v4mapped) == "198.51.100.77"
    finally:
        reset_settings_cache()

    # 3) _is_https_request: 다중/쉼표 X-Forwarded-Proto에서 우측 끝([-1]) 값 채택
    req_spoof_comma = _make_req_raw("127.0.0.1", [("X-Forwarded-Proto", "https, http")])
    assert _is_https_request(req_spoof_comma) is False

    req_spoof_dup = _make_req_raw(
        "127.0.0.1",
        [("X-Forwarded-Proto", "https"), ("X-Forwarded-Proto", "http")],
    )
    assert _is_https_request(req_spoof_dup) is False

    req_valid_dup = _make_req_raw(
        "127.0.0.1",
        [("X-Forwarded-Proto", "http"), ("X-Forwarded-Proto", "https")],
    )
    assert _is_https_request(req_valid_dup) is True

    req_untrusted = _make_req_raw("203.0.113.99", [("X-Forwarded-Proto", "https")])
    assert _is_https_request(req_untrusted) is False

    # 4) SecurityHeadersMiddleware ASGI 경로에서도 다중 X-Forwarded-Proto 우측 끝 적용 확인
    async def _dummy_asgi_app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    mw = SecurityHeadersMiddleware(_dummy_asgi_app)

    async def _run_mw(raw_headers: list[tuple[bytes, bytes]], client_host: str = "127.0.0.1") -> dict[str, str]:
        captured_headers: dict[str, str] = {}

        async def _send(msg: dict[str, Any]) -> None:
            if msg["type"] == "http.response.start":
                for k, v in msg["headers"]:
                    captured_headers[k.decode("latin-1").lower()] = v.decode("latin-1")

        scope = {
            "type": "http",
            "scheme": "http",
            "method": "GET",
            "path": "/health",
            "client": (client_host, 12345),
            "headers": raw_headers,
        }
        await mw(scope, None, _send)
        return captured_headers

    h_spoof = await _run_mw([(b"x-forwarded-proto", b"https"), (b"x-forwarded-proto", b"http")])
    assert "strict-transport-security" not in h_spoof

    h_real = await _run_mw([(b"x-forwarded-proto", b"http"), (b"x-forwarded-proto", b"https")])
    assert "strict-transport-security" in h_real


# ==============================================================================
# 6. login 원자적 INCR+EXPIRE, 429 계정 열거 완화, 비밀번호 재설정 시 잠금 해제
# ==============================================================================


@pytest.mark.security
@pytest.mark.asyncio
async def test_patch6_login_atomic_fail_counter_enumeration_mitigation_and_unlock_on_reset(
    api_client: httpx.AsyncClient,
    db_state: Any,
    raw_redis: Any,
    redis_wrapper: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1) 로그인 실패 시 비원자적 redis.incr/expire 대신 Lua eval로 TTL이 원자적 설정되는지 확인
    async def _forbid_direct_incr(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("Non-atomic redis.incr() must not be called in login")

    monkeypatch.setattr(redis_wrapper, "incr", _forbid_direct_incr)

    # 2) 미존재 계정도 존재 계정과 동일하게 4회 401 -> 5회차 429 반환 (429/401 계정 열거 완화)
    for idx in range(5):
        r_ghost = await api_client.post(
            "/api/v2/auth/login",
            json={"username": "nonexistent_user_enum", "password": f"WrongPass{idx}!"},
        )
        assert r_ghost.status_code == (429 if idx == 4 else 401)
    r_ghost_6 = await api_client.post(
        "/api/v2/auth/login",
        json={"username": "nonexistent_user_enum", "password": "AnyPassword1!"},
    )
    assert r_ghost_6.status_code == 429

    # 3) 존재 계정(student21) 5회 실패 잠금 -> forgot_password 성공 시 잠금/실패 카운터 해제
    await raw_redis.delete("rate_limit:login:127.0.0.1")
    stu21_uuid = "33333333-3333-3333-3333-333333333333"
    for idx in range(5):
        r_fail = await api_client.post(
            "/api/v2/auth/login",
            json={"username": "student21", "password": f"BadPass{idx}!"},
        )
        assert r_fail.status_code == (429 if idx == 4 else 401)
    assert await raw_redis.get(f"login_lockout:{stu21_uuid}") is not None
    assert 0 < await raw_redis.ttl(f"login_fail:{stu21_uuid}") <= 900

    # OTP 발급 -> 검증 -> forgot_password
    r_otp = await api_client.post(
        "/api/v2/auth/send-otp",
        json={"email": "student21@bssm.hs.kr", "purpose": "forgot_password"},
    )
    assert r_otp.status_code == 200
    otp_code = await raw_redis.get("otp:forgot_password:student21@bssm.hs.kr")
    r_ver = await api_client.post(
        "/api/v2/auth/verify-otp",
        json={"email": "student21@bssm.hs.kr", "code": otp_code, "purpose": "forgot_password"},
    )
    assert r_ver.status_code == 200
    reset_tok = r_ver.json()["data"]["reset_token"]

    r_fp = await api_client.post(
        "/api/v2/auth/forgot-password",
        json={"email": "student21@bssm.hs.kr", "reset_token": reset_tok, "new_password": "UnlockedPass1!"},
    )
    assert r_fp.status_code == 200
    assert await raw_redis.get(f"login_lockout:{stu21_uuid}") is None
    assert await raw_redis.get(f"login_fail:{stu21_uuid}") is None

    # 잠금 해제되어 새 비밀번호로 즉시 로그인 성공
    await raw_redis.delete("rate_limit:login:127.0.0.1")
    r_ok = await api_client.post("/api/v2/auth/login", json={"username": "student21", "password": "UnlockedPass1!"})
    assert r_ok.status_code == 200

    # 4) admin_reset_password 성공 시에도 잠금/실패 카운터 해제
    stu22_uuid = "44444444-4444-4444-4444-444444444444"
    await raw_redis.setex(f"login_lockout:{stu22_uuid}", 900, "1")
    await raw_redis.setex(f"login_fail:{stu22_uuid}", 900, "5")

    r_adm = await api_client.post("/api/v2/auth/login", json={"username": "admin01", "password": "AdminPass123!"})
    adm_tok = r_adm.json()["data"]["access_token"]
    r_adm_rst = await api_client.post(
        f"/api/v2/admin/users/{stu22_uuid}/reset-password",
        headers={"Authorization": f"Bearer {adm_tok}"},
    )
    assert r_adm_rst.status_code == 200
    temp_pw = r_adm_rst.json()["data"]["temp_password"]
    assert await raw_redis.get(f"login_lockout:{stu22_uuid}") is None
    assert await raw_redis.get(f"login_fail:{stu22_uuid}") is None

    r_stu22_ok = await api_client.post("/api/v2/auth/login", json={"username": "student22", "password": temp_pw})
    assert r_stu22_ok.status_code == 200


# ==============================================================================
# 7. validate_zip_bomb 심볼릭 링크·드라이브 경로·NUL 차단 및 .xlsx 메모리 상한
# ==============================================================================


@pytest.mark.security
def test_patch7_zip_symlink_drive_path_nul_and_xlsx_xml_memory_cap() -> None:
    assert DEFAULT_MAX_XLSX_UNCOMPRESSED_BYTES < DEFAULT_MAX_ZIP_UNCOMPRESSED_BYTES
    assert DEFAULT_MAX_XLSX_XML_ENTRY_BYTES <= DEFAULT_MAX_XLSX_UNCOMPRESSED_BYTES

    # 1) Unix 심볼릭 링크 차단
    buf_sym = io.BytesIO()
    with zipfile.ZipFile(buf_sym, "w") as zf:
        zi = zipfile.ZipInfo("evil_link")
        zi.create_system = 3
        zi.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(zi, "/etc/passwd")
    with pytest.raises(AppException) as e_sym:
        validate_zip_bomb(buf_sym.getvalue())
    assert e_sym.value.error_code == ErrorCode.INVALID_FILE_TYPE

    # 2) Unix FIFO 특수 파일 차단
    buf_fifo = io.BytesIO()
    with zipfile.ZipFile(buf_fifo, "w") as zf:
        zi = zipfile.ZipInfo("pipe_entry")
        zi.create_system = 3
        zi.external_attr = (stat.S_IFIFO | 0o600) << 16
        zf.writestr(zi, b"")
    with pytest.raises(AppException) as e_fifo:
        validate_zip_bomb(buf_fifo.getvalue())
    assert e_fifo.value.error_code == ErrorCode.INVALID_FILE_TYPE

    # 3) Windows 드라이브 경로 차단 (선행 ./ 우회 포함)
    for bad_drive in ("C:/Windows/win.ini", "c:\\evil.txt", "D:relative.txt", "./C:/Windows/win.ini", ".\\D:rel.txt"):
        buf_drv = io.BytesIO()
        with zipfile.ZipFile(buf_drv, "w") as zf:
            zf.writestr(bad_drive, b"payload")
        with pytest.raises(AppException) as e_drv:
            validate_zip_bomb(buf_drv.getvalue())
        assert e_drv.value.error_code == ErrorCode.INVALID_FILE_TYPE, bad_drive

    # 3-b) 디렉터리 엔트리('/')에 은닉된 Zip Bomb 차단 + 정상 빈 디렉터리 통과
    buf_dir_bomb = io.BytesIO()
    with zipfile.ZipFile(buf_dir_bomb, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("bomb_dir/", b"A" * (2 * 1024 * 1024))
    with pytest.raises(AppException) as e_dir_bomb:
        validate_zip_bomb(buf_dir_bomb.getvalue(), max_uncompressed_bytes=512 * 1024, max_ratio=10.0)
    assert e_dir_bomb.value.error_code in (ErrorCode.FILE_TOO_LARGE, ErrorCode.INVALID_FILE_TYPE)

    buf_dir_ok = io.BytesIO()
    with zipfile.ZipFile(buf_dir_ok, "w") as zf:
        zf.writestr("normal_dir/", b"")
        zf.writestr("normal_dir/hello.txt", b"ok")
    ok_dir_stats = validate_zip_bomb(buf_dir_ok.getvalue())
    assert ok_dir_stats["entry_count"] == 2
    assert ok_dir_stats["total_uncompressed_bytes"] == 2

    # 4) 널 바이트(\x00) 포함 엔트리 차단 (Python ZipInfo 절단을 우회하는 원시 LFH/CD 헤더 NUL 주입 포함)
    buf_nul = io.BytesIO()
    with zipfile.ZipFile(buf_nul, "w") as zf:
        zf.writestr("safe.txtX.pdf", b"payload")
    raw_nul_both = buf_nul.getvalue().replace(b"safe.txtX.pdf", b"safe.txt\x00.pdf")
    with pytest.raises(AppException) as e_nul:
        validate_zip_bomb(raw_nul_both)
    assert e_nul.value.error_code == ErrorCode.INVALID_FILE_TYPE

    # Central Directory에만 NUL이 주입된 변조 ZIP도 차단
    raw_bytes = buf_nul.getvalue()
    last_idx = raw_bytes.rfind(b"safe.txtX.pdf")
    assert last_idx != -1
    raw_nul_cd_only = raw_bytes[:last_idx] + b"safe.txt\x00.pdf" + raw_bytes[last_idx + len(b"safe.txtX.pdf") :]
    with pytest.raises(AppException) as e_nul_cd:
        validate_zip_bomb(raw_nul_cd_only)
    assert e_nul_cd.value.error_code == ErrorCode.INVALID_FILE_TYPE

    # 5) .xlsx 단일 XML 엔트리 상한 초과 차단 (openpyxl DOM 파싱 전 차단)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["hello", "world"])
    xbuf = io.BytesIO()
    wb.save(xbuf)
    # 정상 .xlsx 통과 확인
    stats = validate_xlsx_workbook_limits(xbuf.getvalue())
    assert stats["sheet_count"] == 1

    # 단일 엔트리 XML 상한을 작게 설정하면 FILE_TOO_LARGE로 즉시 차단
    with pytest.raises(AppException) as e_xml_entry:
        validate_xlsx_workbook_limits(xbuf.getvalue(), max_xml_entry_bytes=128)
    assert e_xml_entry.value.error_code == ErrorCode.FILE_TOO_LARGE


# ==============================================================================
# 8. validate_external_url / safe_http_request 제어문자(\r\n\t) 및 백슬래시 차단
# ==============================================================================


@pytest.mark.security
@pytest.mark.asyncio
async def test_patch8_external_url_blocks_control_chars_and_backslash() -> None:
    bad_urls = (
        "https://open.neis.go.kr/hub/schoolInfo\r\nX-Injected: true",
        "https://open.neis.go.kr/hub/\rpath",
        "https://open.neis.go.kr/hub/\npath",
        "https://open.neis.go.kr/hub/\tpath",
        "\nhttps://open.neis.go.kr/hub/schoolInfo",
        "https://open.neis.go.kr/hub/schoolInfo\x00",
        "https://open.neis.go.kr/hub/schoolInfo\x7f",
        "https://open.neis.go.kr\x85/hub/schoolInfo",
        "https://open.neis.go.kr/hub/\u2028schoolInfo",
        "https://open.neis.go.kr/hub/schoolInfo HTTP/1.1",
        "https://@open.neis.go.kr/hub/schoolInfo",
        "https://:@open.neis.go.kr/hub/schoolInfo",
        "https://evil.com\\@open.neis.go.kr/hub/schoolInfo",
    )
    for bad in bad_urls:
        with pytest.raises(AppException) as e_sync:
            validate_external_url(bad, resolve_dns=False)
        assert e_sync.value.error_code == ErrorCode.VALIDATION_ERROR, repr(bad)

        with pytest.raises(AppException) as e_async:
            await validate_external_url_async(bad, resolve_dns=False)
        assert e_async.value.error_code == ErrorCode.VALIDATION_ERROR, repr(bad)

        with pytest.raises(AppException) as e_http:
            await safe_http_request("GET", bad)
        assert e_http.value.error_code == ErrorCode.VALIDATION_ERROR, repr(bad)

    # 정상 URL(앞뒤 일반 공백 포함)은 통과
    assert (
        validate_external_url(
            "  https://open.neis.go.kr/hub/schoolInfo  ",
            allowed_hosts=["open.neis.go.kr"],
            resolve_dns=False,
        )
        == "https://open.neis.go.kr/hub/schoolInfo"
    )
