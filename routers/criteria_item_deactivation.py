from typing import Any

from fastapi import APIRouter, Depends, Path, Query, Request

from core.authorization import Actor, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.security import check_rate_limit, get_client_ip
from schemas.common import SrFormat
from schemas.criteria_item_deactivation import DeactivatedCriteriaItem
from services.criteria_item_deactivation import deactivate_criteria_item

router = APIRouter(tags=["Part B - Criteria"])


@router.delete("/criteria/items/{item_id}")
async def deactivate(
    request: Request,
    item_id: int = Path(ge=1, le=2147483647),
    hard: bool = Query(default=False),
    actor: Actor = Depends(require_roles("admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[DeactivatedCriteriaItem]:
    await check_rate_limit(redis, f"rl:criteria-item-deactivate:{actor.uuid}", limit=60, window_seconds=60)
    data = await deactivate_criteria_item(conn, actor, item_id, get_client_ip(request), hard=hard)
    msg = "평가 항목이 삭제되었습니다." if hard else "평가 항목이 비활성화되었습니다."
    return SrFormat.ok(data=data, message=msg)
