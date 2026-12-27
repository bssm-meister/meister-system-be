"""Core 및 Part A 통합 감사 지적사항(High 2, Medium 4, Low) 회귀 테스트."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import pytest_asyncio

import core.database as db_mod
import core.middleware as mw_mod
from core.database import get_db, get_redis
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


@pytest.mark.security
@pytest.mark.asyncio
async def test_global_body_limit_middleware_and_uploads_preparse_auth(
    api_client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """High 1: 전역 본문 크기 제한(Content-Length & chunked) 413 SrFormat + /uploads 무인증 선차단."""
    monkeypatch.setattr(mw_mod, "DEFAULT_MAX_BODY_BYTES", 64)

    # 1) Content-Length 초과 시 즉시 413 FILE_TOO_LARGE + 보안 헤더
    r_cl = await api_client.post(
        "/api/v2/auth/login",
        content=b'{"username":"u","password":"' + b"x" * 100 + b'"}',
        headers={"Content-Type": "application/json"},
    )
    assert r_cl.status_code == 413
    assert r_cl.json()["code"] == "FILE_TOO_LARGE"
    assert r_cl.headers["X-Content-Type-Options"] == "nosniff"

    # 2) Chunked 스트리밍 초과 시에도 413 FILE_TOO_LARGE
    big = b'{"username":"u","password":"' + b"x" * 100 + b'"}'

    async def chunks() -> AsyncGenerator[bytes, None]:
        yield big[:32]
        yield big[32:]

    r_chunked = await api_client.post(
        "/api/v2/auth/login",
        content=chunks(),
        headers={"Content-Type": "application/json"},
    )
    assert r_chunked.status_code == 413
    assert r_chunked.json()["code"] == "FILE_TOO_LARGE"

    # 3) 무인증 손상 multipart 요청은 파싱 전 401 UNAUTHORIZED 반환 (400 Invalid multipart data 아님)
    r_up = await api_client.post(
        "/api/v2/uploads",
        content=b"corrupted-multipart-payload",
        headers={"Content-Type": "multipart/form-data; boundary=broken"},
    )
    assert r_up.status_code == 401
    assert r_up.json()["code"] == "UNAUTHORIZED"


@pytest.mark.security
@pytest.mark.asyncio
async def test_unauthenticated_and_forged_jwt_never_acquire_db_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """High 2: Authorization 누락·위조 토큰은 get_db() 커넥션 풀을 전혀 획득하지 않고 401 반환."""
    db_called = False

    async def fail_if_db_acquired() -> AsyncGenerator[Any, None]:
        nonlocal db_called
        db_called = True
        raise AssertionError("DB pool should not be acquired for unauthenticated/invalid JWT requests")
        yield

    app.dependency_overrides[get_db] = fail_if_db_acquired
    try:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            r_missing = await client.get("/api/v2/auth/me")
            assert r_missing.status_code == 401
            assert r_missing.json()["code"] == "UNAUTHORIZED"

            r_forged = await client.get(
                "/api/v2/auth/me",
                headers={"Authorization": "Bearer not.a.valid.jwt"},
            )
            assert r_forged.status_code == 401
            assert r_forged.json()["code"] == "UNAUTHORIZED"
    finally:
        app.dependency_overrides.clear()

    assert db_called is False


@pytest.mark.asyncio
async def test_starlette_http_exceptions_return_sr_format(api_client: httpx.AsyncClient) -> None:
    """Med 6: Starlette 404/405 예외도 SrFormat 표준 8필드로 반환."""
    r404 = await api_client.get("/api/v2/nonexistent-endpoint-check")
    assert r404.status_code == 404
    body404 = r404.json()
    assert {"status", "code", "message", "data", "metadata", "status_code", "success", "error"} <= set(body404)
    assert body404["success"] is False

    r405 = await api_client.delete("/health")
    assert r405.status_code == 405
    assert r405.json()["code"] == "HTTP_ERROR"


@pytest.mark.asyncio
async def test_codebook_returns_only_active_year_merit_rules(
    api_client: httpx.AsyncClient,
    db_state: Any,
) -> None:
    """Med 4: GET /api/v2/codebook은 ACTIVE 학년도의 상벌점 규칙만 반환."""
    db_state.academic_years.append({"year_id": 2, "year": 2025, "status": "CLOSED", "is_activated": False})
    db_state.merit_rules.append(
        {
            "rule_id": 99,
            "year_id": 2,
            "rule_code": "OLD-99",
            "type": "MERIT",
            "title": "폐지된 과거 규칙",
            "default_points": 1.0,
            "is_active": True,
            "display_order": 99,
        }
    )

    adm_tok = (
        await api_client.post("/api/v2/auth/login", json={"username": "admin01", "password": "AdminPass123!"})
    ).json()["data"]["access_token"]
    r = await api_client.get("/api/v2/codebook", headers={"Authorization": f"Bearer {adm_tok}"})
    assert r.status_code == 200
    codes = [m["code"] for m in r.json()["data"]["merit_rules"]]
    assert "MR-01" in codes
    assert "OLD-99" not in codes


@pytest.mark.asyncio
async def test_audit_logs_date_validation_kst_boundary_like_escape_and_json_details(
    api_client: httpx.AsyncClient,
    db_state: Any,
) -> None:
    """Med 5 & Low: 잘못된 날짜(2026-02-31) 400 차단, KST 경계 필터, LIKE 이스케이프, JSON/KST 정규화."""
    adm_tok = (
        await api_client.post("/api/v2/auth/login", json={"username": "admin01", "password": "AdminPass123!"})
    ).json()["data"]["access_token"]

    # 1) 잘못된 달력 날짜는 400 차단 (500 방지)
    r_bad = await api_client.get(
        "/api/v2/admin/audit-logs?start_date=2026-02-31",
        headers={"Authorization": f"Bearer {adm_tok}"},
    )
    assert r_bad.status_code == 400

    # 2) 2026-05-01 16:00 UTC == 2026-05-02 01:00 KST -> KST 2026-05-02 조회 시 포함되어야 함
    db_state.system_audit_logs.append(
        {
            "log_id": 9001,
            "actor_uuid": "00000000-0000-0000-0000-000000000001",
            "actor_id": "pct_user",
            "actor_name": "홍%길동",
            "actor_role": "admin",
            "action_type": "TEST_KST",
            "target_type": "system",
            "target_id": "1",
            "target_name": "n",
            "ip_address": "127.0.0.1",
            "details": '{"key": "val"}',
            "created_at": datetime(2026, 5, 1, 16, 0, tzinfo=UTC),
        }
    )
    r_kst = await api_client.get(
        "/api/v2/admin/audit-logs?action_type=TEST_KST&start_date=2026-05-02&end_date=2026-05-02&keyword=%25",
        headers={"Authorization": f"Bearer {adm_tok}"},
    )
    assert r_kst.status_code == 200
    items = r_kst.json()["data"]
    assert len(items) == 1
    assert items[0]["details"] == {"key": "val"}
    assert items[0]["created_at"].endswith("+09:00")
    assert items[0]["created_at"].startswith("2026-05-02T01:00:00")


@pytest.mark.security
@pytest.mark.asyncio
async def test_get_db_closes_corrupted_connection_on_reset_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Med 8: get_db() 종료 시 rollback/autocommit(True) 실패하면 conn.close()로 손상 커넥션 폐기."""
    fake_conn = MagicMock()
    fake_conn.get_autocommit.return_value = False
    fake_conn.rollback = AsyncMock(side_effect=RuntimeError("broken socket"))
    fake_conn.autocommit = AsyncMock()
    fake_conn.close = MagicMock()

    class FakePool:
        @asynccontextmanager
        async def acquire(self):
            yield fake_conn

    monkeypatch.setattr(db_mod, "pool", FakePool())

    gen = get_db()
    acquired = await anext(gen)
    assert acquired is fake_conn
    with pytest.raises(StopAsyncIteration):
        await anext(gen)

    fake_conn.close.assert_called_once()


@pytest.mark.security
@pytest.mark.asyncio
async def test_system_endpoints_rate_limited(api_client: httpx.AsyncClient) -> None:
    """Low: /codebook, /notifications/unread-count, /admin/audit-logs 등 Rate Limit 429 적용."""
    stu_tok = (
        await api_client.post("/api/v2/auth/login", json={"username": "student21", "password": "StudentPass123!"})
    ).json()["data"]["access_token"]

    got_429 = False
    for _ in range(125):
        r = await api_client.get("/api/v2/notifications/unread-count", headers={"Authorization": f"Bearer {stu_tok}"})
        if r.status_code == 429:
            got_429 = True
            assert r.json()["code"] == "RATE_LIMIT_EXCEEDED"
            break
    assert got_429 is True


@pytest.mark.security
@pytest.mark.asyncio
async def test_change_email_rejects_student_table_email_conflict(
    api_client: httpx.AsyncClient,
    db_state: Any,
    raw_redis: Any,
) -> None:
    """Low: users 테이블과 달리 students.email에만 존재하는 중복 이메일도 사전 차단."""
    from core.security import TokenPurpose, create_purpose_token

    stu1_tok = (
        await api_client.post("/api/v2/auth/login", json={"username": "student21", "password": "StudentPass123!"})
    ).json()["data"]["access_token"]
    stu1_uuid = "33333333-3333-3333-3333-333333333333"
    # student22의 students.email만 별도로 설정해 교차 테이블 충돌 재현
    db_state.students[1]["email"] = "only_in_students@bssm.hs.kr"
    tok = create_purpose_token(
        stu1_uuid,
        TokenPurpose.EMAIL_CHANGE,
        jti="jti-stu-dup",
        extra_claims={"email": "only_in_students@bssm.hs.kr"},
    )
    await raw_redis.setex(f"one_time_token:{TokenPurpose.EMAIL_CHANGE.value}:jti-stu-dup", 600, "only_in_students@bssm.hs.kr")

    r = await api_client.patch(
        "/api/v2/auth/email",
        headers={"Authorization": f"Bearer {stu1_tok}"},
        json={
            "password": "StudentPass123!",
            "new_email": "only_in_students@bssm.hs.kr",
            "email_change_token": tok,
        },
    )
    assert r.status_code == 409
    assert r.json()["code"] == "DUPLICATE_LOGIN_ID"
