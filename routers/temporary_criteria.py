from typing import Any

from fastapi import APIRouter, Depends, Request

from core.authorization import Actor, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.security import check_rate_limit, get_client_ip
from schemas.common import SrFormat
from schemas.temporary_criteria import TemporaryItemCreate, TemporaryItemView
from services.temporary_criteria import create_temporary_item

router = APIRouter(tags=["Part B - Criteria"])


@router.post("/criteria/items/temporary", status_code=201)
async def create(
    body: TemporaryItemCreate,
    request: Request,
    actor: Actor = Depends(require_roles("teacher")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[TemporaryItemView]:
    await check_rate_limit(redis, f"rl:temporary-item:{actor.uuid}", limit=20, window_seconds=60)
    return SrFormat.ok(
        data=await create_temporary_item(conn, actor, body, get_client_ip(request)),
        message="일회용 임시 평가 항목이 생성되었습니다.", status_code=201,
    )
