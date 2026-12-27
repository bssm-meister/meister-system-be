from typing import Any

from fastapi import APIRouter, Depends, Path, Query, Request

from core.audit import record_audit_log
from core.authorization import Actor, authorize_student_access, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.security import check_rate_limit, get_client_ip
from schemas.common import SrFormat
from schemas.student_annual_status import AnnualCertificationStatus
from services.student_annual_status import load_annual_status, resolve_annual_year

router = APIRouter(tags=["Part B - Students"])


@router.get("/students/{student_id}/certification-status")
async def get_annual_status(
    request: Request,
    student_id: int = Path(ge=1, le=2147483647),
    year: int | None = Query(default=None, ge=1, le=9999),
    actor: Actor = Depends(require_roles("student", "teacher", "admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[AnnualCertificationStatus]:
    await check_rate_limit(redis, f"rl:annual-status:{actor.uuid}", limit=120, window_seconds=60)
    if actor.role == "student":
        await authorize_student_access(actor, student_id, conn, year=year, request=request)
    year = await resolve_annual_year(conn, year)
    if actor.role != "student":
        await authorize_student_access(actor, student_id, conn, year=year, request=request)
    data = AnnualCertificationStatus.model_validate(await load_annual_status(conn, student_id, year))
    await record_audit_log(
        conn, actor=actor, action_type="ANNUAL_CERTIFICATION_READ", target_type="students",
        target_id=student_id, ip_address=get_client_ip(request), details={"year": year}, raise_on_error=True,
    )
    return SrFormat.ok(data=data, message="당해 학년도 인증 현황을 조회했습니다.")
