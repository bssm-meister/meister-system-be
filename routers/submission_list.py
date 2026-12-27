from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from core.authorization import Actor, authorize_student_access, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.exceptions import AppException, ErrorCode
from core.security import check_rate_limit
from schemas.common import SrFormat
from schemas.submission_list import SubmissionListRow
from services.submission_list import list_submissions

router = APIRouter(tags=["Part B - Submissions"])


@router.get("/submissions")
async def submissions(
    request: Request,
    student_id: int | None = Query(default=None, ge=1, le=2147483647),
    year: int | None = Query(default=None, ge=1000, le=9998),
    area_id: int | None = Query(default=None, ge=1, le=2147483647),
    status_code: int | None = Query(default=None, ge=1, le=8),
    page: int = Query(default=1, ge=1, le=10000),
    size: int = Query(default=20, ge=1, le=100),
    actor: Actor = Depends(require_roles("student", "teacher", "admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[list[SubmissionListRow]]:
    await check_rate_limit(redis, f"rl:submission-list:{actor.uuid}", limit=120, window_seconds=60)
    if actor.role == "student" and student_id is None:
        student_id = actor.student_id
        if student_id is None:
            raise AppException(ErrorCode.FORBIDDEN)
    # Teacher scope is evaluated for each submission's academic year, including direct grants.
    if student_id is not None and actor.role != "teacher":
        await authorize_student_access(actor, student_id, conn, year=year, request=request)
    data, metadata = await list_submissions(conn, actor, student_id, year, area_id, status_code, page, size, request)
    return SrFormat.ok(data=data, metadata=metadata, message="증빙 목록을 조회했습니다.")
