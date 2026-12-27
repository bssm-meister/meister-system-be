from typing import Any

from fastapi import APIRouter, Depends, Path, Request

from core.authorization import Actor, authorize_submission_access, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.security import check_rate_limit
from schemas.common import SrFormat
from schemas.submission_appeals import SubmissionAppeal, SubmissionAppealView
from services.submission_appeals import submit_appeal

router = APIRouter(tags=["Part B - Submissions"])


@router.post("/submissions/{submission_id}/appeal")
async def appeal(
    body: SubmissionAppeal,
    request: Request,
    submission_id: int = Path(ge=1, le=2147483647),
    actor: Actor = Depends(require_roles("student")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[SubmissionAppealView]:
    await check_rate_limit(redis, f"rl:submission-appeal:{actor.uuid}", limit=20, window_seconds=60)
    await authorize_submission_access(actor, submission_id, conn, action="appeal", request=request)
    return SrFormat.ok(data=await submit_appeal(conn, actor, submission_id, body, request),
                       message="이의신청이 정상 접수되었습니다.")
