from typing import Any

from asyncmy.cursors import DictCursor
from fastapi import APIRouter, Depends, Path, Request
from pydantic import BaseModel

from core.audit import record_audit_log
from core.authorization import Actor, authorize_student_access, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.security import check_rate_limit, get_client_ip
from schemas.common import SrFormat
from services.calculator import round_decimal
from services.student_annual_status import load_annual_status, resolve_annual_year
from services.student_cumulative_status import cumulative_record, load_cumulative_status

router = APIRouter(tags=["Part B - Teachers"])


class DetailArea(BaseModel):
    area_id: int
    area_name: str
    score: float
    max_score: float


class DetailVolunteerHours(BaseModel):
    cumulative_hours: float
    is_85h_fulfilled: bool


class TeacherStudentDetail(BaseModel):
    student_id: int
    name: str
    grade: int
    class_num: int
    number: int
    total_score: float
    target_score: float
    achievement_rate: float
    area_scores: list[DetailArea]
    volunteer_hours: DetailVolunteerHours
    net_demerit_points: float


def build_detail(student_id, name, annual, cumulative, target_score):
    volunteer = cumulative["volunteer_requirement"]
    return TeacherStudentDetail(
        student_id=student_id, name=name, grade=annual["grade"],
        class_num=annual["class_no"], number=annual["number"],
        total_score=annual["total_score"], target_score=target_score,
        achievement_rate=round_decimal(annual["total_score"] * 100 / target_score, 2) if target_score else 0.0,
        area_scores=[
            DetailArea(area_id=area["area_id"], area_name=area["name"], score=area["score"], max_score=area["max_score"])
            for area in annual["areas"]
        ],
        volunteer_hours=DetailVolunteerHours(
            cumulative_hours=volunteer["completed_hours"], is_85h_fulfilled=volunteer["is_satisfied"],
        ),
        net_demerit_points=annual["net_demerits"],
    )


@router.get("/teachers/students/{student_id}")
async def teacher_student_detail(
    request: Request,
    student_id: int = Path(ge=1, le=2147483647),
    actor: Actor = Depends(require_roles("teacher", "admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[TeacherStudentDetail]:
    await check_rate_limit(redis, f"rl:teacher-student-detail:{actor.uuid}", limit=60, window_seconds=60)
    year = await resolve_annual_year(conn, None)
    await authorize_student_access(actor, student_id, conn, year=year, request=request)
    records = await cumulative_record(conn, student_id, through_year=year)
    annual = await load_annual_status(conn, student_id, year)
    cumulative = await load_cumulative_status(conn, student_id, records, include_yearly_summary=False)
    async with conn.cursor(cursor=DictCursor) as cur:
        await cur.execute(
            """SELECT p.min_total_score FROM certification_policies p
            JOIN academic_years y ON y.year_id=p.year_id WHERE y.year=%s""", (year,),
        )
        policy = await cur.fetchone()
    target = policy["min_total_score"] if policy else None
    target_score = float(target) if target is not None else annual["max_possible_score"]
    detail = build_detail(student_id, records[0]["name"], annual, cumulative, target_score)
    await record_audit_log(
        conn, actor=actor, action_type="TEACHER_STUDENT_DETAIL_READ", target_type="students",
        target_id=student_id, ip_address=get_client_ip(request), details={"year": year}, raise_on_error=True,
    )
    return SrFormat.ok(data=detail, message="학생 상세 역량 현황을 조회했습니다.")
