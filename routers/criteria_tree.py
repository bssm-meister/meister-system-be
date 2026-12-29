from typing import Any

from fastapi import APIRouter, Depends, Query

from core.authorization import Actor, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.security import check_rate_limit
from schemas.common import SrFormat
from schemas.criteria_tree import CriteriaTreeArea
from services.criteria_tree import load_criteria_tree

router = APIRouter(tags=["Part B - Criteria"])


@router.get("/criteria")
async def criteria_tree(
    year: int | None = Query(default=None, ge=1000, le=9998),
    grade: int | None = Query(default=None, ge=0, le=3),
    include_inactive: bool = False,
    actor: Actor = Depends(require_roles("student", "teacher", "admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[list[CriteriaTreeArea]]:
    await check_rate_limit(redis, f"rl:criteria-tree:{actor.uuid}", limit=120, window_seconds=60)
    effective_include_inactive = include_inactive and actor.role == "admin"
    return SrFormat.ok(
        data=await load_criteria_tree(conn, year, grade, include_inactive=effective_include_inactive),
        message="평가 기준 트리를 조회했습니다.",
    )
