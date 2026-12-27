from typing import Any

from fastapi import APIRouter, Depends, Path, Request

from core.authorization import Actor, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.security import check_rate_limit, get_client_ip
from schemas.common import SrFormat
from schemas.criteria_item_update import CriteriaItemUpdate, CriteriaItemUpdated
from services.criteria_item_update import update_criteria_item

router = APIRouter(tags=["Part B - Criteria"])


@router.patch("/criteria/items/{item_id}")
async def patch_criteria_item(
    body: CriteriaItemUpdate,
    request: Request,
    item_id: int = Path(ge=1, le=2147483647),
    actor: Actor = Depends(require_roles("admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[CriteriaItemUpdated]:
    await check_rate_limit(redis, f"rl:criteria-item-update:{actor.uuid}", limit=60, window_seconds=60)
    result = await update_criteria_item(conn, actor, item_id, body, get_client_ip(request))
    return SrFormat.ok(data=result, message="세부 평가 항목이 성공적으로 수정되었습니다.")
