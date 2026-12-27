from typing import Any

from fastapi import APIRouter, Depends, Path, Request

from core.authorization import Actor, authorize_submission_access, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.security import check_rate_limit
from schemas.auth import UploadTicketResponse
from schemas.common import SrFormat
from services.submission_tickets import issue_submission_ticket

router = APIRouter(tags=["Part B - Submissions"])


@router.post("/submissions/{submission_id}/download-ticket")
async def download_ticket(
    request: Request,
    submission_id: int = Path(ge=1, le=2147483647),
    actor: Actor = Depends(require_roles("student", "teacher", "admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[UploadTicketResponse]:
    await check_rate_limit(redis, f"rl:submission-ticket:{actor.uuid}", limit=60, window_seconds=60)
    await authorize_submission_access(actor, submission_id, conn, action="download_ticket", request=request)
    return SrFormat.ok(data=await issue_submission_ticket(conn, redis, actor, submission_id, request),
                       message="증빙 다운로드 티켓이 발급되었습니다.")
