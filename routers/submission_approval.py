from typing import Any

from fastapi import APIRouter, Depends, Path, Request

from core.authorization import Actor, authorize_submission_access, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.exceptions import AppException, ErrorCode
from core.security import check_rate_limit
from schemas.common import SrFormat
from schemas.submission_approval import SubmissionApproval, SubmissionApprovalView
from services.submission_approval import approve_submission

router = APIRouter(tags=["Part B - Submissions"])


@router.patch("/submissions/{submission_id}/approve")
async def approve(
    body: SubmissionApproval,
    request: Request,
    submission_id: int = Path(ge=1, le=2147483647),
    actor: Actor = Depends(require_roles("student", "teacher", "admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[SubmissionApprovalView]:
    await check_rate_limit(redis, f"rl:submission-approve:{actor.uuid}", limit=60, window_seconds=60)
    if actor.role != "teacher" or actor.teachers_id is None:
        raise AppException(ErrorCode.FORBIDDEN_EVALUATOR)
    await authorize_submission_access(actor, submission_id, conn, action="approve", request=request)
    return SrFormat.ok(data=await approve_submission(conn, actor, submission_id, body, request),
                       message="증빙이 성공적으로 확인 승인되었습니다.")
