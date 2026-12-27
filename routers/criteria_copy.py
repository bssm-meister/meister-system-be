from typing import Any

from fastapi import APIRouter, Depends, Request

from core.authorization import Actor, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.security import check_rate_limit, get_client_ip
from schemas.common import SrFormat
from schemas.criteria_copy import CopyResult, Year
from services.calculator import copy_criteria_from_year

router = APIRouter(tags=["Part B - Criteria"])


@router.post("/years/{target_year}/copy-from/{source_year}")
async def copy(
    target_year: Year,
    source_year: Year,
    request: Request,
    actor: Actor = Depends(require_roles("admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[CopyResult]:
    await check_rate_limit(redis, f"rl:criteria_copy:{actor.uuid}", limit=20, window_seconds=60)
    counts = await copy_criteria_from_year(
        conn, source_year, target_year, actor.uuid, actor=actor, ip_address=get_client_ip(request)
    )
    return SrFormat.ok(
        data=CopyResult(**{k: counts[k] for k in CopyResult.model_fields}), message="평가 기준을 복제했습니다."
    )
