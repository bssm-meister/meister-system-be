from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from core.audit import record_audit_log
from core.authorization import Actor, require_roles, resolve_teacher_scope
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.security import check_rate_limit, get_client_ip
from schemas.common import SrFormat
from services.partc_scope import academic_year, teacher_for_year
from services.teacher_monthly_evaluation import monthly_evaluations

router = APIRouter(tags=["Part B - Teachers"])


class MonthlyStudent(BaseModel):
    student_id: int
    name: str
    class_no: int
    number: int
    evaluation_status: Literal["COMPLETED", "PENDING"]
    score: float


class MonthlyEvaluation(BaseModel):
    academic_year: int
    grade: int
    evaluation_month: int
    is_closed: bool
    total_students: int
    evaluated_count: int
    pending_count: int
    items: list[MonthlyStudent]


@router.get("/teachers/evaluations/monthly")
async def teacher_monthly_evaluation(
    request: Request,
    month: int = Query(..., ge=3, le=7),
    class_no: int | None = Query(None, ge=1, le=127),
    year: int | None = Query(None, ge=1000, le=9998),
    actor: Actor = Depends(require_roles("teacher", "admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[MonthlyEvaluation]:
    await check_rate_limit(redis, f"rl:monthly-evaluations:{actor.uuid}", limit=60, window_seconds=60)
    ay = await academic_year(conn, year)
    teacher = await teacher_for_year(conn, actor, ay["year_id"])
    scope = await resolve_teacher_scope(teacher, conn, requested_grade=3, requested_class=class_no, request=request)
    result = await monthly_evaluations(conn, ay, month, scope["class_no"])
    await record_audit_log(
        conn, actor=actor, action_type="MONTHLY_EVALUATION_READ", target_type="academic_years",
        target_id=ay["year_id"], ip_address=get_client_ip(request),
        details={"month": month, "class_no": scope["class_no"]}, raise_on_error=True,
    )
    return SrFormat.ok(data=MonthlyEvaluation(**result), message="3학년 1학기 월별 평가 현황을 조회했습니다.")
