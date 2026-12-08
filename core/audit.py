"""
core/audit.py - 민감키 자동 마스킹 기반 시스템 종합 감사 로그 모듈.
"""

from __future__ import annotations

from enum import StrEnum
import json
import logging
from typing import Any, Dict, Optional, Union

from core.exceptions import AppException, ErrorCode

logger = logging.getLogger("meister.audit")

REDACTED_VALUE = "[REDACTED]"


class AuditAction(StrEnum):
    """감사 로그 표준 액션명 단일 진실 공급원(SSOT)."""

    LOGIN = "LOGIN"
    LOGIN_FAILED = "LOGIN_FAILED"
    LOGOUT = "LOGOUT"
    TOKEN_REFRESH = "TOKEN_REFRESH"
    REGISTER = "REGISTER"
    PASSWORD_CHANGE = "PASSWORD_CHANGE"
    PASSWORD_CHANGE_FAILED = "PASSWORD_CHANGE_FAILED"
    FORCE_CHANGE_PASSWORD = "FORCE_CHANGE_PASSWORD"
    FORCE_CHANGE_PASSWORD_FAILED = "FORCE_CHANGE_PASSWORD_FAILED"
    PASSWORD_RESET_SELF = "PASSWORD_RESET_SELF"
    ADMIN_RESET_PASSWORD = "ADMIN_RESET_PASSWORD"
    ADMIN_PASSWORD_RESET = "ADMIN_RESET_PASSWORD"  # 하위 호환 별칭
    EMAIL_CHANGE = "EMAIL_CHANGE"
    EMAIL_CHANGE_FAILED = "EMAIL_CHANGE_FAILED"
    ROLE_CHANGE = "ROLE_CHANGE"
    DELEGATED_PERMISSION_CHANGE = "DELEGATED_PERMISSION_CHANGE"
    SCORE_MODIFY = "SCORE_MODIFY"
    PROMOTION_CONFIRM = "PROMOTION_CONFIRM"
    PII_PURGE = "PII_PURGE"
    SYSTEM_PURGE = "SYSTEM_PURGE"
    STORAGE_GC = "STORAGE_GC"
    FILE_UPLOAD = "FILE_UPLOAD"
    CLASS_SCOPE_VIOLATION = "FORBIDDEN_CLASS_ACCESS"
    FORBIDDEN_CLASS_ACCESS = "FORBIDDEN_CLASS_ACCESS"


CRITICAL_AUDIT_ACTIONS = frozenset(
    {
        AuditAction.ADMIN_RESET_PASSWORD.value,
        "ADMIN_PASSWORD_RESET",
        AuditAction.PASSWORD_CHANGE.value,
        AuditAction.FORCE_CHANGE_PASSWORD.value,
        AuditAction.PASSWORD_RESET_SELF.value,
        AuditAction.EMAIL_CHANGE.value,
        AuditAction.ROLE_CHANGE.value,
        AuditAction.DELEGATED_PERMISSION_CHANGE.value,
        AuditAction.SCORE_MODIFY.value,
        AuditAction.PROMOTION_CONFIRM.value,
        AuditAction.PII_PURGE.value,
        AuditAction.SYSTEM_PURGE.value,
        AuditAction.STORAGE_GC.value,
    }
)

SENSITIVE_KEYS = frozenset(
    {
        "password",
        "passwd",
        "new_password",
        "old_password",
        "current_password",
        "password_hash",
        "secret",
        "jwt_secret",
        "jwt_secret_key",
        "token",
        "access_token",
        "refresh_token",
        "reset_token",
        "register_token",
        "email_change_token",
        "otp",
        "otp_code",
        "authorization",
        "bearer",
        "api_key",
        "apikey",
        "smtp_password",
    }
)


def _is_sensitive_key(key: str) -> bool:
    lowered = key.strip().lower()
    if lowered in SENSITIVE_KEYS:
        return True
    return any(marker in lowered for marker in ("password", "passwd", "secret", "token", "otp", "authorization"))


def redact_sensitive_data(data: Any) -> Any:
    """딕셔너리·리스트 내부의 민감 키 값을 재귀적으로 '[REDACTED]'로 마스킹합니다."""
    if isinstance(data, dict):
        sanitized: Dict[str, Any] = {}
        for k, v in data.items():
            key_str = str(k)
            if _is_sensitive_key(key_str):
                sanitized[key_str] = REDACTED_VALUE
            else:
                sanitized[key_str] = redact_sensitive_data(v)
        return sanitized
    if isinstance(data, list):
        return [redact_sensitive_data(item) for item in data]
    if isinstance(data, tuple):
        return [redact_sensitive_data(item) for item in data]
    return data


async def write_audit_log(
    conn: Any,
    *,
    actor_uuid: Optional[str] = None,
    actor_id: Optional[str] = None,
    actor_name: Optional[str] = None,
    actor_role: str = "system",
    action_type: str,
    target_type: str,
    target_id: Optional[Union[int, str]] = None,
    target_name: Optional[str] = None,
    ip_address: Optional[str] = None,
    details: Optional[Any] = None,
    raise_on_error: Optional[bool] = None,
) -> None:
    """
    `system_audit_logs` 테이블에 파라미터 바인딩으로 감사 로그를 기록합니다.
    details 내 민감 정보는 저장 전에 자동으로 `[REDACTED]` 처리됩니다.
    - `raise_on_error=True` 또는 `CRITICAL_AUDIT_ACTIONS`에 해당하는 민감 액션은
      감사 로그 기록 실패 시 예외를 삼키지 않고 즉시 전파하여 트랜잭션을 중단합니다.
    """
    details_json: Optional[str] = None
    if details is not None:
        redacted = redact_sensitive_data(details)
        if isinstance(redacted, (dict, list)):
            details_json = json.dumps(redacted, ensure_ascii=False, default=str)
        else:
            details_json = json.dumps({"value": str(redacted)}, ensure_ascii=False)

    target_id_str = str(target_id)[:100] if target_id is not None else None
    target_name_str = str(target_name)[:100] if target_name is not None else None
    actor_id_str = str(actor_id)[:50] if actor_id is not None else None
    actor_name_str = str(actor_name)[:50] if actor_name is not None else None
    actor_role_str = str(actor_role or "system")[:20].lower()

    sql = """
        INSERT INTO system_audit_logs (
            actor_uuid, actor_id, actor_name, actor_role,
            action_type, target_type, target_id, target_name,
            ip_address, details, created_at
        ) VALUES (
            %s, %s, %s, %s,
            %s, %s, %s, %s,
            %s, %s, NOW()
        )
    """
    try:
        async with conn.cursor() as cur:
            await cur.execute(
                sql,
                (
                    actor_uuid,
                    actor_id_str,
                    actor_name_str,
                    actor_role_str,
                    action_type[:50],
                    target_type[:50],
                    target_id_str,
                    target_name_str,
                    ip_address[:45] if ip_address else None,
                    details_json,
                ),
            )
    except Exception as exc:
        logger.error("감사 로그 기록 실패 [%s/%s]: %s", action_type, target_type, type(exc).__name__)
        should_raise = (
            raise_on_error
            if raise_on_error is not None
            else (action_type.strip().upper() in CRITICAL_AUDIT_ACTIONS)
        )
        if should_raise:
            raise AppException(
                ErrorCode.INTERNAL_SERVER_ERROR,
                "감사 로그 기록에 실패하여 보안상 요청을 중단했습니다.",
            ) from exc


async def record_audit_log(
    conn: Any,
    actor: Optional[Any] = None,
    action_type: str = "UNKNOWN",
    target_type: str = "SYSTEM",
    target_id: Optional[Union[int, str]] = None,
    target_name: Optional[str] = None,
    details: Optional[Any] = None,
    ip_address: Optional[str] = None,
    raise_on_error: Optional[bool] = None,
) -> None:
    """Actor 객체 또는 dict를 받아 `write_audit_log`로 위임하는 편의 래퍼."""
    actor_uuid = None
    actor_id = None
    actor_name = None
    actor_role = "system"

    if actor is not None:
        if isinstance(actor, dict):
            actor_uuid = actor.get("uuid") or actor.get("sub")
            actor_id = actor.get("id")
            actor_name = actor.get("name")
            actor_role = str(actor.get("role") or "system")
        else:
            actor_uuid = getattr(actor, "uuid", None)
            actor_id = getattr(actor, "id", None)
            actor_name = getattr(actor, "name", None)
            actor_role = str(getattr(actor, "role", "system") or "system")

    await write_audit_log(
        conn,
        actor_uuid=actor_uuid,
        actor_id=actor_id,
        actor_name=actor_name,
        actor_role=actor_role,
        action_type=action_type,
        target_type=target_type,
        target_id=target_id,
        target_name=target_name,
        ip_address=ip_address,
        details=details,
        raise_on_error=raise_on_error,
    )
