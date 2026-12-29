from typing import Any

from fastapi import APIRouter, Depends, Request

from core.authorization import Actor, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.security import check_rate_limit, get_client_ip
from schemas.common import SrFormat
from schemas.years import ChangedYear, ChangeYear, DeletedYear, NewYear, Year, YearView
from services import years as year_service

router = APIRouter(tags=["Part B - Criteria"])


@router.get("/years")
async def years(
    actor: Actor = Depends(require_roles("student", "teacher", "admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[list[YearView]]:
    await check_rate_limit(redis, f"rl:years:{actor.uuid}", limit=120, window_seconds=60)
    return SrFormat.ok(data=await year_service.years(conn), message="학년도 목록을 조회했습니다.")


@router.post("/years", status_code=201)
async def create(
    body: NewYear,
    request: Request,
    actor: Actor = Depends(require_roles("admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[NewYear]:
    await check_rate_limit(redis, f"rl:years:{actor.uuid}", limit=120, window_seconds=60)
    return SrFormat.ok(
        data=await year_service.create_year(conn, actor, body, get_client_ip(request), redis=redis),
        status_code=201,
        message="신규 학년도가 생성되었습니다.",
    )


@router.patch("/years/{year}")
async def change(
    year: Year,
    body: ChangeYear,
    request: Request,
    actor: Actor = Depends(require_roles("admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[ChangedYear]:
    await check_rate_limit(redis, f"rl:years:{actor.uuid}", limit=120, window_seconds=60)
    return SrFormat.ok(
        data=ChangedYear(**await year_service.change_year(conn, actor, year, body, get_client_ip(request))),
        message="학년도 운영 상태가 변경되었습니다.",
    )


@router.delete("/years/{year}")
async def delete(
    year: Year,
    request: Request,
    actor: Actor = Depends(require_roles("admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[DeletedYear]:
    await check_rate_limit(redis, f"rl:years:{actor.uuid}", limit=120, window_seconds=60)
    return SrFormat.ok(
        data=DeletedYear(**await year_service.delete_year(conn, actor, year, get_client_ip(request))),
        message="학년도가 삭제되었습니다.",
    )
