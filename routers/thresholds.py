from typing import Any

from fastapi import APIRouter, Depends, Path, Request

from core.authorization import Actor, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.security import check_rate_limit, get_client_ip
from schemas.common import SrFormat
from schemas.thresholds import Grade, Threshold, ThresholdBatch, ThresholdDeleteResult, ThresholdSaveResult, Year
from services import thresholds as threshold_service

router = APIRouter(tags=["Part B - Criteria"])


@router.get("/criteria/grade-thresholds")
async def thresholds(
    year: Year | None = None,
    grade: Grade | None = None,
    actor: Actor = Depends(require_roles("student", "teacher", "admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[list[Threshold]]:
    await check_rate_limit(redis, f"rl:thresholds:{actor.uuid}", limit=120, window_seconds=60)
    return SrFormat.ok(
        data=await threshold_service.threshold_views(conn, year, grade), message="동적 등급 급간 기준을 조회했습니다."
    )


@router.put("/criteria/grade-thresholds")
async def save(
    body: ThresholdBatch,
    request: Request,
    actor: Actor = Depends(require_roles("admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[ThresholdSaveResult]:
    await check_rate_limit(redis, f"rl:thresholds:{actor.uuid}", limit=120, window_seconds=60)
    return SrFormat.ok(
        data=ThresholdSaveResult(**await threshold_service.save_thresholds(conn, actor, body, get_client_ip(request))),
        message="동적 등급 급간 기준이 저장되었습니다.",
    )


@router.delete("/criteria/grade-thresholds/{area_id}")
async def remove(
    request: Request,
    year: Year,
    grade: Grade,
    area_id: int = Path(gt=0, le=2147483647),
    actor: Actor = Depends(require_roles("admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[ThresholdDeleteResult]:
    await check_rate_limit(redis, f"rl:thresholds:{actor.uuid}", limit=120, window_seconds=60)
    return SrFormat.ok(
        data=ThresholdDeleteResult(
            **await threshold_service.remove_threshold(conn, actor, year, grade, area_id, get_client_ip(request))
        ),
        message="학년별 급간을 삭제했습니다.",
    )
