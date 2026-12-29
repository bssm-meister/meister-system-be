from typing import Any

from fastapi import APIRouter, Depends, Path, Request

from core.audit import record_audit_log
from core.authorization import Actor, authorize_student_access, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.exceptions import AppException, ErrorCode
from core.security import check_rate_limit, get_client_ip
from schemas.common import SrFormat
from services.student_cumulative_status import cumulative_record, load_cumulative_status

router = APIRouter(tags=["Part B - Students"])


@router.get("/students/{student_id}/cumulative-certification")
async def cumulative_status(
    request: Request,
    student_id: int = Path(ge=1, le=2147483647),
    actor: Actor = Depends(require_roles("student", "teacher", "admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[dict[str, Any]]:
    await check_rate_limit(redis, f"rl:cumulative-status:{actor.uuid}", limit=60, window_seconds=60)
    if actor.role == "student":
        await authorize_student_access(actor, student_id, conn, request=request)
    records = await cumulative_record(conn, student_id)
    if actor.role != "student":
        try:
            await authorize_student_access(actor, student_id, conn, year_id=records[0]["year_id"], request=request)
        except AppException as exc:
            if actor.role == "teacher" and exc.error_code in (ErrorCode.FORBIDDEN_CLASS_ACCESS, ErrorCode.USER_NOT_FOUND):
                raise AppException(ErrorCode.NOT_FOUND) from exc
            raise
    result = await load_cumulative_status(conn, student_id, records)
    await record_audit_log(
        conn, actor=actor, action_type="CUMULATIVE_CERTIFICATION_READ", target_type="students",
        target_id=student_id, ip_address=get_client_ip(request), details={"year": records[0]["year"]},
        raise_on_error=True,
    )
    return SrFormat.ok(data=result, message="3년 누적 및 졸업 최종 인증 현황을 조회했습니다.")
