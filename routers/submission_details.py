from typing import Any

from fastapi import APIRouter, Depends, Path, Request

from core.authorization import Actor, authorize_submission_access, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.security import check_rate_limit
from schemas.common import SrFormat
from schemas.submission_details import SubmissionDetailView
from services.submission_details import load_submission_detail

router = APIRouter(tags=["Part B - Submissions"])


@router.get("/submissions/{submission_id}")
async def detail(
    request: Request,
    submission_id: int = Path(ge=1, le=2147483647),
    actor: Actor = Depends(require_roles("student", "teacher", "admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[SubmissionDetailView]:
    await check_rate_limit(redis, f"rl:submission-detail:{actor.uuid}", limit=120, window_seconds=60)
    await authorize_submission_access(actor, submission_id, conn, action="read", request=request)
    return SrFormat.ok(data=await load_submission_detail(conn, actor, submission_id, request),
                       message="증빙 상세 정보를 조회했습니다.")
