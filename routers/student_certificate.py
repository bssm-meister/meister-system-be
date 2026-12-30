import json
from datetime import date
from typing import Any, Literal

from asyncmy.cursors import DictCursor
from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import BaseModel

from core.audit import record_audit_log
from core.authorization import Actor, authorize_student_access, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.exceptions import AppException, ErrorCode
from core.security import check_rate_limit, get_client_ip
from schemas.common import SrFormat
from services.student_annual_status import load_annual_status, resolve_annual_year

router = APIRouter(tags=["Part B - Students"])


class CertificateScores(BaseModel):
    job_basic: float
    major_tech: float
    personality: float
    humanities: float
    language: float
    total: float


class CertificateAreaGrades(BaseModel):
    job_basic: str = "미달성"
    major_tech: str = "미달성"
    personality: str = "미달성"
    humanities: str = "미달성"
    language: str = "미달성"


class CertificateView(BaseModel):
    certificate_no: str | None
    student_name: str
    birth_date: date | None = None
    department: str | None = None
    grade: int
    class_no: int
    number: int
    awarded_date: date | None
    principal_name: str = "부산소프트웨어마이스터고등학교장"
    scores: CertificateScores
    area_grades: CertificateAreaGrades | None = None


_AREA_FIELD_MAP = {
    "직업기초능력": "job_basic",
    "전문기술역량": "major_tech",
    "인성/직업의식": "personality",
    "인문학적 소양": "humanities",
    "외국어 능력": "language",
}


def _format_grade_label(grade: Any) -> str:
    value = str(grade or "").strip()
    if value in {"S", "A", "B", "C", "D"}:
        return f"{value}등급"
    return value or "미달성"


def certificate_scores(areas, total):
    scores = {}
    for area in areas:
        if not isinstance(area, dict):
            raise AppException(ErrorCode.CONFLICT, "인증 영역 기록을 확인하세요.")
        name = area.get("area_name", area.get("name"))
        if name in _AREA_FIELD_MAP:
            key = _AREA_FIELD_MAP[name]
            if key in scores:
                raise AppException(ErrorCode.CONFLICT, "인증 영역이 중복되었습니다.")
            scores[key] = area.get("total_score", area.get("score"))
    if len(scores) != len(_AREA_FIELD_MAP) or any(value is None for value in scores.values()):
        raise AppException(ErrorCode.CONFLICT, "공식 5개 인증 영역을 확인하세요.")
    return CertificateScores(**scores, total=total)


def certificate_area_grades(areas) -> CertificateAreaGrades:
    grades = {}
    for area in areas:
        if not isinstance(area, dict):
            continue
        name = area.get("area_name", area.get("name"))
        if name in _AREA_FIELD_MAP:
            grades[_AREA_FIELD_MAP[name]] = _format_grade_label(area.get("grade"))
    return CertificateAreaGrades(**grades)


async def student_year_record(conn, student_id, year):
    async with conn.cursor(cursor=DictCursor) as cur:
        await cur.execute(
            """SELECT s.name,r.grade,r.class AS class_no,r.number,r.department FROM students s
            JOIN users u ON u.uuid=s.uuid JOIN student_academic_records r ON r.student_id=s.student_id
            JOIN academic_years y ON y.year_id=r.year_id
            WHERE s.student_id=%s AND y.year=%s AND COALESCE(s.is_deleted,FALSE)=FALSE
            AND u.is_deleted=FALSE AND (s.retention_until IS NULL OR s.retention_until>=CURDATE())
            AND r.record_status NOT IN ('TRANSFERRED_OUT','DROPPED_OUT','LEAVE')""",
            (student_id, year),
        )
        record = await cur.fetchone()
    if not record:
        raise AppException(ErrorCode.NOT_FOUND)
    return record


@router.get("/students/{student_id}/certificate")
async def student_certificate(
    request: Request,
    student_id: int = Path(ge=1, le=2147483647),
    certificate_type: Literal["yearly", "graduation"] = Query(default="yearly", alias="type"),
    actor: Actor = Depends(require_roles("student", "teacher", "admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[CertificateView]:
    await check_rate_limit(redis, f"rl:certificate-read:{actor.uuid}", limit=60, window_seconds=60)
    if actor.role == "student":
        await authorize_student_access(actor, student_id, conn, request=request)
    if certificate_type == "yearly":
        year = await resolve_annual_year(conn, None)
        if actor.role != "student":
            await authorize_student_access(actor, student_id, conn, year=year, request=request)
        record = await student_year_record(conn, student_id, year)
        annual = await load_annual_status(conn, student_id, year)
        result = CertificateView(
            certificate_no=None, student_name=record["name"], department=record.get("department"),
            grade=record["grade"], class_no=record["class_no"], number=record["number"], awarded_date=None,
            scores=certificate_scores(annual["areas"], annual["total_score"]),
            area_grades=certificate_area_grades(annual["areas"]),
        )
    else:
        async with conn.cursor(cursor=DictCursor) as cur:
            await cur.execute(
                """SELECT a.serial_no,a.award_date,a.assessment_json,y.year
                FROM certification_awards a JOIN academic_years y ON y.year_id=a.year_id
                WHERE a.student_id=%s""", (student_id,),
            )
            award = await cur.fetchone()
        if not award:
            raise AppException(ErrorCode.NOT_FOUND, "수여된 인증서가 없습니다.")
        year = award["year"]
        if actor.role != "student":
            await authorize_student_access(actor, student_id, conn, year=year, request=request)
        record = await student_year_record(conn, student_id, year)
        snapshot = award["assessment_json"]
        if isinstance(snapshot, (str, bytes)):
            try:
                snapshot = json.loads(snapshot)
            except (ValueError, TypeError) as exc:
                raise AppException(ErrorCode.CONFLICT, "인증서 사정 기록을 확인하세요.") from exc
        if (
            not isinstance(snapshot, dict)
            or not isinstance(snapshot.get("name"), str)
            or not isinstance(snapshot.get("area_cumulative"), list)
            or not isinstance(snapshot.get("cumulative_score"), (int, float))
            or not award["serial_no"]
        ):
            raise AppException(ErrorCode.CONFLICT, "인증서 사정 기록을 확인하세요.")
        result = CertificateView(
            certificate_no=award["serial_no"], student_name=snapshot["name"], department=record.get("department"),
            grade=record["grade"], class_no=record["class_no"], number=record["number"], awarded_date=award["award_date"],
            scores=certificate_scores(snapshot["area_cumulative"], snapshot["cumulative_score"]),
            area_grades=certificate_area_grades(snapshot["area_cumulative"]),
        )
    await record_audit_log(
        conn, actor=actor, action_type="CERTIFICATE_READ", target_type="students", target_id=student_id,
        ip_address=get_client_ip(request), details={"year": year, "type": certificate_type}, raise_on_error=True,
    )
    return SrFormat.ok(data=result, message="인증서 인쇄 정형 데이터를 조회했습니다.")
