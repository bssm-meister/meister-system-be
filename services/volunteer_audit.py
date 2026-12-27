"""허용된 계획서 조회·변경마다 PII를 제외한 추적 정보를 같은 트랜잭션에 기록합니다."""

from typing import Any

from fastapi import Request

from core.audit import write_audit_log
from core.authorization import Actor
from core.security import get_client_ip


async def audit_plan(
    conn: Any,
    actor: Actor,
    action: str,
    plan_id: int | None = None,
    *,
    request: Request | None = None,
    row: dict | None = None,
    details: dict | None = None,
    target_type: str = "VOLUNTEER_PLAN",
) -> None:
    payload = {
        "operation": action,
        "request_id": getattr(request.state, "request_id", None) if request is not None else None,
        "method": request.method if request is not None else "INTERNAL",
        "actor_uuid": actor.uuid,
        "actor_role": actor.role,
    }
    if row is not None:
        payload.update({key: row[key] for key in ("student_id", "year_id", "version", "status") if key in row})
    payload.update(details or {})
    await write_audit_log(
        conn,
        actor_uuid=actor.uuid,
        actor_id=actor.id,
        actor_name=actor.name,
        actor_role=actor.role,
        action_type=action,
        target_type=target_type,
        target_id=plan_id,
        ip_address=get_client_ip(request),
        details=payload,
        raise_on_error=True,
    )
