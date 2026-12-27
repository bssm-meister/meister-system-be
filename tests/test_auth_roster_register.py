"""A안 tests: DB roster-match signup (students & teachers) and standalone admin_registration_code."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import ValidationError

from core.audit import AuditAction
from core.config import get_settings
from core.database import get_db, get_redis
from core.security import TokenPurpose, create_purpose_token
from main import app
from routers import auth as auth_router
from schemas.auth import RegisterRequest, SendOtpRequest
from services.account_imports import INVITE_ONLY_MARKER


def test_roster_field_validation():
    req = SendOtpRequest(
        email="stu@bssm.hs.kr",
        purpose="register",
        student_number="2107",
        name="김민준",
    )
    assert (req.grade, req.class_no, req.number) == (2, 1, 7)

    # Consistent explicit fields allowed
    reg = RegisterRequest(
        id="stu2107",
        password="StrongPassword!1",
        name="김민준",
        email="stu@bssm.hs.kr",
        register_token="tok",
        terms_agreed=True,
        terms_version="2026-01-01",
        privacy_agreed=True,
        privacy_version="2026-01-01",
        student_number="2107",
        grade=2,
        class_no=1,
        number=7,
    )
    assert (reg.grade, reg.class_no, reg.number) == (2, 1, 7)

    # Inconsistent student_number vs grade/class_no/number
    with pytest.raises(ValidationError):
        SendOtpRequest(email="stu@bssm.hs.kr", purpose="register", student_number="2107", grade=3)
    with pytest.raises(ValidationError):
        SendOtpRequest(email="stu@bssm.hs.kr", purpose="register", student_number="2107", class_no=2)
    with pytest.raises(ValidationError):
        SendOtpRequest(email="stu@bssm.hs.kr", purpose="register", student_number="2107", number=9)

    # Zero class or number in GCCN
    with pytest.raises(ValidationError):
        SendOtpRequest(email="stu@bssm.hs.kr", purpose="register", student_number="2007")
    with pytest.raises(ValidationError):
        SendOtpRequest(email="stu@bssm.hs.kr", purpose="register", student_number="2100")

    # Partial grade/class_no/number rejected
    with pytest.raises(ValidationError):
        SendOtpRequest(email="stu@bssm.hs.kr", purpose="register", grade=2, class_no=1)

    # Invalid format
    with pytest.raises(ValidationError):
        SendOtpRequest(email="stu@bssm.hs.kr", purpose="register", student_number="4101")


class _ScriptedCursor:
    def __init__(self, responses: list, rowcounts: list[int] | None = None):
        self._responses = list(responses)
        self._rowcounts = list(rowcounts or [])
        self.executed: list[tuple[str, tuple]] = []
        self.rowcount = 1
        self.lastrowid = 1

    async def execute(self, sql: str, params=()):
        self.executed.append((sql, tuple(params)))
        if self._rowcounts:
            self.rowcount = self._rowcounts.pop(0)
        else:
            self.rowcount = 1

    async def fetchone(self):
        return self._responses.pop(0) if self._responses else None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False


class _ScriptedConn:
    def __init__(self, cursor: _ScriptedCursor):
        self._cursor = cursor
        self.committed = False
        self.rolled_back = False

    def cursor(self, **_kwargs):
        return self._cursor

    async def autocommit(self, _flag: bool):
        return None

    async def commit(self):
        self.committed = True

    async def rollback(self):
        self.rolled_back = True


async def _issue_reg_token(redis_wrapper, email: str) -> str:
    jti = str(uuid.uuid4())
    await redis_wrapper.setex(f"one_time_token:{TokenPurpose.REGISTER.value}:{jti}", 600, email)
    return create_purpose_token(email, TokenPurpose.REGISTER, jti=jti, extra_claims={"email": email})


def _reg_payload(email: str, token: str, **extra):
    return {
        "id": "new_user_01",
        "password": "StrongPassword!1",
        "name": "김민준",
        "email": email,
        "register_token": token,
        "terms_agreed": True,
        "terms_version": "2026-01-01",
        "privacy_agreed": True,
        "privacy_version": "2026-01-01",
        **extra,
    }


def _patch_acquire_db(monkeypatch, conn):
    @asynccontextmanager
    async def _fake_acquire(*_args, **_kwargs):
        yield conn

    monkeypatch.setattr(auth_router, "acquire_db", _fake_acquire)


def _patch_cfg(monkeypatch, *, admin_code="ADMIN-SECRET-2026", allow_ips=()):
    base = get_settings()
    cfg = SimpleNamespace(
        **{
            **base.model_dump(),
            "ADMIN_REGISTRATION_CODE": admin_code,
            "ADMIN_ALLOWED_IPS": list(allow_ips),
        }
    )
    monkeypatch.setattr(auth_router, "get_settings", lambda: cfg)
    return cfg


@pytest.mark.parametrize(
    "student_row,expected_status",
    [
        ({"student_id": 10, "uuid": None, "name": "김민준", "user_password": None, "user_deleted": None}, 200),
        (
            {
                "student_id": 10,
                "uuid": "u-placeholder",
                "name": "김민준",
                "user_password": INVITE_ONLY_MARKER,
                "user_deleted": 0,
            },
            200,
        ),
        (
            {
                "student_id": 10,
                "uuid": "u-active",
                "name": "김민준",
                "user_password": "$2b$12$realhashvalue",
                "user_deleted": 0,
            },
            409,
        ),
        (
            {
                "student_id": 10,
                "uuid": "u-deleted",
                "name": "김민준",
                "user_password": INVITE_ONLY_MARKER,
                "user_deleted": 1,
            },
            409,
        ),
        (None, 404),
    ],
)
async def test_send_otp_student_roster_states(monkeypatch, redis_wrapper, student_row, expected_status):
    cur = _ScriptedCursor([student_row])
    _patch_acquire_db(monkeypatch, _ScriptedConn(cur))
    monkeypatch.setattr(auth_router, "send_otp_email", AsyncMock())
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/api/v2/auth/send-otp",
            json={
                "email": f"stu{expected_status}@bssm.hs.kr",
                "purpose": "register",
                "student_number": "2107",
                "name": "김민준",
                "roster_role": "student",
            },
        )
    assert resp.status_code == expected_status


@pytest.mark.parametrize(
    "teacher_row,expected_status",
    [
        ({"teachers_id": 3, "uuid": None, "name": "이서연", "user_password": None, "user_deleted": None}, 200),
        (
            {
                "teachers_id": 3,
                "uuid": "t-placeholder",
                "name": "이서연",
                "user_password": INVITE_ONLY_MARKER,
                "user_deleted": 0,
            },
            200,
        ),
        (
            {
                "teachers_id": 3,
                "uuid": "t-active",
                "name": "이서연",
                "user_password": "$2b$12$realhashvalue",
                "user_deleted": 0,
            },
            409,
        ),
        (None, 404),
    ],
)
async def test_send_otp_teacher_roster_states(monkeypatch, redis_wrapper, teacher_row, expected_status):
    cur = _ScriptedCursor([teacher_row])
    _patch_acquire_db(monkeypatch, _ScriptedConn(cur))
    monkeypatch.setattr(auth_router, "send_otp_email", AsyncMock())
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/api/v2/auth/send-otp",
            json={
                "email": f"tch{expected_status}@bssm.hs.kr",
                "purpose": "register",
                "roster_role": "teacher",
                "name": "이서연",
            },
        )
    assert resp.status_code == expected_status


async def test_send_otp_admin_code_and_ip_and_dup(monkeypatch, redis_wrapper):
    _patch_cfg(monkeypatch, admin_code="ADM-OK-123", allow_ips=["127.0.0.1/32"])
    audit = AsyncMock()
    monkeypatch.setattr(auth_router, "record_audit_log", audit)
    monkeypatch.setattr(auth_router, "send_otp_email", AsyncMock())
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)

    # Success
    _patch_acquire_db(monkeypatch, _ScriptedConn(_ScriptedCursor([None])))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        ok = await client.post(
            "/api/v2/auth/send-otp",
            json={"email": "newadm@bssm.hs.kr", "purpose": "register", "admin_registration_code": "ADM-OK-123"},
        )
        assert ok.status_code == 200

        # Duplicate email -> 409
        _patch_acquire_db(monkeypatch, _ScriptedConn(_ScriptedCursor([{"uuid": "existing"}])))
        dup = await client.post(
            "/api/v2/auth/send-otp",
            json={"email": "dupadm@bssm.hs.kr", "purpose": "register", "admin_registration_code": "ADM-OK-123"},
        )
        assert dup.status_code == 409

        # Wrong code -> 403 + audit
        _patch_acquire_db(monkeypatch, _ScriptedConn(_ScriptedCursor([])))
        bad = await client.post(
            "/api/v2/auth/send-otp",
            json={"email": "badadm@bssm.hs.kr", "purpose": "register", "admin_registration_code": "WRONG"},
        )
        assert bad.status_code == 403
        assert audit.await_args.kwargs["action_type"] == AuditAction.ADMIN_REGISTER_FAILED

        # IP denied -> 403 + audit
        _patch_cfg(monkeypatch, admin_code="ADM-OK-123", allow_ips=["192.0.2.1/32"])
        denied = await client.post(
            "/api/v2/auth/send-otp",
            json={"email": "ipadm@bssm.hs.kr", "purpose": "register", "admin_registration_code": "ADM-OK-123"},
        )
        assert denied.status_code == 403
        assert audit.await_args.kwargs["action_type"] == AuditAction.ADMIN_IP_DENIED


async def test_register_standalone_admin_code(monkeypatch, redis_wrapper):
    _patch_cfg(monkeypatch, admin_code="ADM-OK-123", allow_ips=["127.0.0.1/32"])
    audit = AsyncMock()
    monkeypatch.setattr(auth_router, "record_audit_log", audit)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)

    email = "adm_new@bssm.hs.kr"
    token = await _issue_reg_token(redis_wrapper, email)
    cur = _ScriptedCursor([None])  # duplicate check -> None
    conn = _ScriptedConn(cur)
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: conn)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        res = await client.post(
            "/api/v2/auth/register",
            json=_reg_payload(email, token, admin_registration_code="ADM-OK-123"),
        )
    assert res.status_code == 201
    assert conn.committed is True
    assert any("INSERT INTO users" in sql and "FALSE" in sql for sql, _ in cur.executed)
    assert any("INSERT INTO user_policy_consents" in sql for sql, _ in cur.executed)
    assert audit.await_args.kwargs["action_type"] == AuditAction.REGISTER
    assert audit.await_args.kwargs["actor"]["role"] == "admin"

    # Wrong code -> 403 + rollback + audit
    token2 = await _issue_reg_token(redis_wrapper, "adm_bad@bssm.hs.kr")
    conn2 = _ScriptedConn(_ScriptedCursor([]))
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: conn2)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        bad = await client.post(
            "/api/v2/auth/register",
            json=_reg_payload("adm_bad@bssm.hs.kr", token2, admin_registration_code="WRONG"),
        )
    assert bad.status_code == 403
    assert conn2.rolled_back is True
    assert audit.await_args.kwargs["action_type"] == AuditAction.ADMIN_REGISTER_FAILED

    # IP denied -> 403 + rollback + audit
    _patch_cfg(monkeypatch, admin_code="ADM-OK-123", allow_ips=["192.0.2.1/32"])
    token3 = await _issue_reg_token(redis_wrapper, "adm_ip@bssm.hs.kr")
    conn3 = _ScriptedConn(_ScriptedCursor([]))
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: conn3)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        denied = await client.post(
            "/api/v2/auth/register",
            json=_reg_payload("adm_ip@bssm.hs.kr", token3, admin_registration_code="ADM-OK-123"),
        )
    assert denied.status_code == 403
    assert conn3.rolled_back is True
    assert audit.await_args.kwargs["action_type"] == AuditAction.ADMIN_IP_DENIED


async def test_register_student_roster_null_uuid(monkeypatch, redis_wrapper):
    audit = AsyncMock()
    monkeypatch.setattr(auth_router, "record_audit_log", audit)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)

    email = "stu2107@bssm.hs.kr"
    token = await _issue_reg_token(redis_wrapper, email)
    cur = _ScriptedCursor(
        [
            {"roster_pk": 10, "uuid": None, "name": "김민준", "user_password": None, "user_deleted": None},
            None,  # dup check
        ]
    )
    conn = _ScriptedConn(cur)
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: conn)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        res = await client.post(
            "/api/v2/auth/register",
            json=_reg_payload(email, token, student_number="2107", roster_role="student"),
        )
    assert res.status_code == 201
    assert conn.committed is True
    assert any("INSERT INTO users" in sql for sql, _ in cur.executed)
    assert any("UPDATE students SET uuid = %s WHERE student_id = %s AND uuid IS NULL" in sql for sql, _ in cur.executed)
    assert audit.await_args.kwargs["actor"]["role"] == "student"


async def test_register_student_roster_activates_invite_only_placeholder(monkeypatch, redis_wrapper):
    audit = AsyncMock()
    monkeypatch.setattr(auth_router, "record_audit_log", audit)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)

    email = "stu2108@bssm.hs.kr"
    placeholder_uuid = str(uuid.uuid4())
    token = await _issue_reg_token(redis_wrapper, email)
    cur = _ScriptedCursor(
        [
            {
                "roster_pk": 11,
                "uuid": placeholder_uuid,
                "name": "김민준",
                "user_password": INVITE_ONLY_MARKER,
                "user_deleted": 0,
            },
            None,  # id uniqueness check
        ]
    )
    conn = _ScriptedConn(cur)
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: conn)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        res = await client.post(
            "/api/v2/auth/register",
            json=_reg_payload(email, token, student_number="2108", roster_role="student"),
        )
    assert res.status_code == 201
    assert res.json()["data"]["uuid"] == placeholder_uuid
    assert conn.committed is True
    assert any("UPDATE users" in sql and "password = %s" in sql for sql, _ in cur.executed)
    assert any("ON DUPLICATE KEY UPDATE" in sql for sql, _ in cur.executed)


async def test_register_teacher_roster_and_rejections(monkeypatch, redis_wrapper):
    audit = AsyncMock()
    monkeypatch.setattr(auth_router, "record_audit_log", audit)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)

    # Success with uuid IS NULL
    email = "t_new@bssm.hs.kr"
    token = await _issue_reg_token(redis_wrapper, email)
    cur = _ScriptedCursor(
        [
            {"roster_pk": 5, "uuid": None, "name": "이서연", "user_password": None, "user_deleted": None},
            None,  # dup check
        ]
    )
    conn = _ScriptedConn(cur)
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: conn)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        res = await client.post(
            "/api/v2/auth/register",
            json=_reg_payload(email, token, name="이서연", roster_role="teacher"),
        )
    assert res.status_code == 201
    assert conn.committed is True
    assert any("UPDATE teachers SET uuid = %s WHERE teachers_id = %s AND uuid IS NULL" in sql for sql, _ in cur.executed)
    assert audit.await_args.kwargs["actor"]["role"] == "teacher"

    # Already active teacher -> 409
    token_dup = await _issue_reg_token(redis_wrapper, "t_dup@bssm.hs.kr")
    conn_dup = _ScriptedConn(
        _ScriptedCursor(
            [
                {
                    "roster_pk": 6,
                    "uuid": "u-active",
                    "name": "이서연",
                    "user_password": "$2b$12$realhashvalue",
                    "user_deleted": 0,
                }
            ]
        )
    )
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: conn_dup)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        res_dup = await client.post(
            "/api/v2/auth/register",
            json=_reg_payload("t_dup@bssm.hs.kr", token_dup, name="이서연", roster_role="teacher"),
        )
    assert res_dup.status_code == 409

    # Mismatch teacher -> 404
    token_miss = await _issue_reg_token(redis_wrapper, "t_miss@bssm.hs.kr")
    conn_miss = _ScriptedConn(_ScriptedCursor([None]))
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: conn_miss)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        res_miss = await client.post(
            "/api/v2/auth/register",
            json=_reg_payload("t_miss@bssm.hs.kr", token_miss, name="없는사람", roster_role="teacher"),
        )
    assert res_miss.status_code == 404
