from typing import Any

from fastapi import APIRouter, Depends, Path, Query, Request

from core.authorization import Actor, authorize_student_access, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.security import check_rate_limit
from schemas.common import SrFormat
from schemas.submission_list import StudentSubmissionsView
from services.submission_list import list_submissions

router = APIRouter(tags=["Part B - Students"])


@router.get("/students/{student_id}/submissions")
async def student_submissions(
    request: Request,
    student_id: int = Path(ge=1, le=2147483647),
    year: int | None = Query(default=None, ge=1000, le=9998),
    status_code: int | None = Query(default=None, ge=1, le=8),
    area_id: int | None = Query(default=None, ge=1, le=2147483647),
    page: int = Query(default=1, ge=1, le=10000),
    size: int = Query(default=20, ge=1, le=100),
    actor: Actor = Depends(require_roles("student", "teacher", "admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[StudentSubmissionsView]:
    await check_rate_limit(redis, f"rl:student-submissions:{actor.uuid}", limit=120, window_seconds=60)
    await authorize_student_access(actor, student_id, conn, year=year, request=request)
    items, metadata = await list_submissions(
        conn, actor, student_id, year, area_id, status_code, page, size, request, student_view=True,
    )
    return SrFormat.ok(
        data=StudentSubmissionsView(total=metadata.total_elements, items=items),
        metadata=metadata,
        message="학생 제출물 목록을 성공적으로 조회했습니다.",
    )
