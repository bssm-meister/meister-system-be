from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from core.audit import record_audit_log
from core.authorization import Actor, require_roles, resolve_teacher_scope
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.security import check_rate_limit, get_client_ip
from schemas.common import SrFormat
from services.partc_scope import academic_year, teacher_for_year
from services.teacher_dashboard import dashboard_metrics

router = APIRouter(tags=["Part B - Teachers"])


class DashboardMetrics(BaseModel):
    academic_year: int
    pending_submissions_count: int = 0
    appeals_count: int = 0
    pending_volunteer_plans_count: int = 0
    pending_volunteer_records_count: int = 0
    threshold_alert_students_count: int = 0
    class_achievement_rate: float = 0.0


@router.get("/teachers/dashboard")
async def teacher_dashboard(
    request: Request,
    year: int | None = Query(default=None, ge=1000, le=9998),
    actor: Actor = Depends(require_roles("teacher", "admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[DashboardMetrics]:
    await check_rate_limit(redis, f"rl:teacher-dashboard:{actor.uuid}", limit=60, window_seconds=60)
    ay = await academic_year(conn, year)
    teacher = await teacher_for_year(conn, actor, ay["year_id"])
    if teacher.role == "teacher" and (
        teacher.position not in ("정담임", "부담임") or teacher.grade is None or teacher.class_no is None
    ):
        data = DashboardMetrics(academic_year=ay["year"])
    else:
        scope = await resolve_teacher_scope(teacher, conn, request=request)
        data = DashboardMetrics(**await dashboard_metrics(conn, ay, scope))
    await record_audit_log(
        conn, actor=actor, action_type="TEACHER_DASHBOARD_READ", target_type="academic_years",
        target_id=ay["year_id"], ip_address=get_client_ip(request), details={"year": ay["year"]}, raise_on_error=True,
    )
    return SrFormat.ok(data=data, message="교사 대시보드 데이터를 조회했습니다.")
