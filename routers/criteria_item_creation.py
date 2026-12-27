from typing import Any

from fastapi import APIRouter, Depends, Path, Request

from core.authorization import Actor, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.security import check_rate_limit, get_client_ip
from schemas.common import SrFormat
from schemas.criteria_item_creation import CreatedCriteriaItem, CriteriaItemCreate
from services.criteria_item_creation import create_criteria_item

router = APIRouter(tags=["Part B - Criteria"])


@router.post("/criteria/areas/{area_id}/items", status_code=201)
async def create(
    body: CriteriaItemCreate,
    request: Request,
    area_id: int = Path(ge=1, le=2147483647),
    actor: Actor = Depends(require_roles("admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[CreatedCriteriaItem]:
    await check_rate_limit(redis, f"rl:criteria-item-create:{actor.uuid}", limit=60, window_seconds=60)
    return SrFormat.ok(data=await create_criteria_item(conn, actor, area_id, body, get_client_ip(request)),
                       message="평가 항목이 생성되었습니다.", status_code=201)
