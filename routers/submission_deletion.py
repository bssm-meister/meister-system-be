from typing import Any

from fastapi import APIRouter, Depends, Path, Query, Request

from core.authorization import Actor, authorize_submission_access, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.security import check_rate_limit
from schemas.common import SrFormat
from services.submission_deletion import delete_submission

router = APIRouter(tags=["Part B - Submissions"])


@router.delete("/submissions/{submission_id}")
async def delete(
    request: Request,
    version: int = Query(ge=1, le=2147483646),
    submission_id: int = Path(ge=1, le=2147483647),
    actor: Actor = Depends(require_roles("student", "teacher", "admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[None]:
    await check_rate_limit(redis, f"rl:submission-delete:{actor.uuid}", limit=60, window_seconds=60)
    await authorize_submission_access(actor, submission_id, conn, action="delete", request=request)
    await delete_submission(conn, actor, submission_id, version, request)
    return SrFormat.ok(message="제출물이 삭제되었습니다.")
