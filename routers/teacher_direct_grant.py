from typing import Any

from fastapi import APIRouter, Depends, Request

from core.authorization import Actor, authorize_student_access, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.security import check_rate_limit, get_client_ip
from schemas.common import SrFormat
from schemas.teacher_direct_grant import DirectGrant, DirectGrantView
from services.teacher_direct_grant import grant_direct

router = APIRouter(tags=["Part B - Submissions"])


@router.post("/submissions/direct", status_code=201)
async def teacher_direct_grant(
    body: DirectGrant,
    request: Request,
    actor: Actor = Depends(require_roles("teacher")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[DirectGrantView]:
    await check_rate_limit(redis, f"rl:teacher-direct-grant:{actor.uuid}", limit=60, window_seconds=60)
    await authorize_student_access(actor, body.student_id, conn, action="teacher_direct_grant", request=request)
    data = await grant_direct(conn, actor, body, get_client_ip(request), activity_date=body.activity_date)
    return SrFormat.ok(data=data, status_code=201, message="교사 직접 실적이 등록되어 즉시 인정 완료되었습니다.")
