from typing import Any

from fastapi import APIRouter, Depends, Path, Request

from core.authorization import Actor, authorize_submission_access, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.security import check_rate_limit
from schemas.common import SrFormat
from schemas.submission_appeal_review import AppealReview, AppealReviewView
from services.submission_appeal_review import review_appeal

router = APIRouter(tags=["Part B - Submissions"])


@router.post("/submissions/{submission_id}/appeal/review")
async def appeal_review(
    body: AppealReview,
    request: Request,
    submission_id: int = Path(ge=1, le=2147483647),
    actor: Actor = Depends(require_roles("teacher", "admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[AppealReviewView]:
    await check_rate_limit(redis, f"rl:appeal-review:{actor.uuid}", limit=60, window_seconds=60)
    await authorize_submission_access(actor, submission_id, conn, action="appeal_review", request=request)
    data = await review_appeal(conn, actor, submission_id, body, request)
    return SrFormat.ok(data=data, message="이의신청 심사가 완료되었습니다.")
