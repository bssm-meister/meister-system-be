from typing import Any

from asyncmy.errors import MySQLError
from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from starlette.concurrency import run_in_threadpool

from core.authorization import Actor, require_admin
from core.database import get_db, get_redis
from core.exceptions import AppException, ErrorCode
from core.security import check_rate_limit, get_client_ip
from schemas.common import SrFormat
from schemas.promotions import (
    Confirmed,
    Prepare,
    Prepared,
    Preview,
    Reassign,
    Reassigned,
    Review,
    Reviewed,
    RosterRequest,
    Uploaded,
)
from services import promotions
from services.promotion_roster import parse_roster

router = APIRouter(prefix="/admin/promotions", tags=["Part D - Admin Ops & AI"])


async def execute(operation, message):
    try:
        data = await operation
    except MySQLError as exc:
        raise AppException(ErrorCode.SERVICE_UNAVAILABLE) from exc
    return SrFormat.ok(data=data, message=message)


@router.post("/prepare")
async def prepare(
    request: Request,
    body: Prepare,
    actor: Actor = Depends(require_admin),
    conn: Any = Depends(get_db),
    redis: Any = Depends(get_redis),
) -> SrFormat[Prepared]:
    await check_rate_limit(redis, f"rl:promotions:prepare:{actor.uuid}", limit=120, window_seconds=60)
    return await execute(
        promotions.prepare(conn, actor, body, get_client_ip(request)), "학년도 준비와 기준 복제를 완료했습니다."
    )


@router.post("/assignments/upload")
async def upload(
    request: Request,
    target_year: int = Form(..., ge=1000, le=9998),
    file: UploadFile = File(...),
    actor: Actor = Depends(require_admin),
    conn: Any = Depends(get_db),
    redis: Any = Depends(get_redis),
) -> SrFormat[Uploaded]:
    await check_rate_limit(redis, f"rl:promotions:upload:{actor.uuid}", limit=6, window_seconds=60)
    if not (file.filename or "").lower().endswith(".xlsx"):
        raise AppException(ErrorCode.INVALID_FILE_TYPE)
    limit = 50 * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise AppException(ErrorCode.FILE_TOO_LARGE)
    roster = await run_in_threadpool(parse_roster, data)
    return await execute(
        promotions.upload(conn, actor, target_year, roster, get_client_ip(request)), "반편성 명단을 적재했습니다."
    )


@router.post("/preview")
async def preview(
    request: Request,
    body: RosterRequest,
    actor: Actor = Depends(require_admin),
    conn: Any = Depends(get_db),
    redis: Any = Depends(get_redis),
) -> SrFormat[Preview]:
    await check_rate_limit(redis, f"rl:promotions:preview:{actor.uuid}", limit=120, window_seconds=60)
    return await execute(promotions.preview(conn, actor, body, get_client_ip(request)), "진급 미리보기를 생성했습니다.")


@router.patch("/students/{student_id}/status")
async def review(
    request: Request,
    student_id: int,
    body: Review,
    actor: Actor = Depends(require_admin),
    conn: Any = Depends(get_db),
    redis: Any = Depends(get_redis),
) -> SrFormat[Reviewed]:
    await check_rate_limit(redis, f"rl:promotions:review:{actor.uuid}", limit=120, window_seconds=60)
    return await execute(
        promotions.review(conn, actor, student_id, body, get_client_ip(request)), "학적 변동 검수를 기록했습니다."
    )


@router.post("/teachers/reassign")
async def reassign(
    request: Request,
    body: Reassign,
    actor: Actor = Depends(require_admin),
    conn: Any = Depends(get_db),
    redis: Any = Depends(get_redis),
) -> SrFormat[Reassigned]:
    await check_rate_limit(redis, f"rl:promotions:reassign:{actor.uuid}", limit=120, window_seconds=60)
    return await execute(
        promotions.reassign(conn, actor, body, get_client_ip(request)), "확정 시 반영할 교사 배정을 저장했습니다."
    )


@router.post("/confirm")
async def confirm(
    request: Request,
    body: RosterRequest,
    actor: Actor = Depends(require_admin),
    conn: Any = Depends(get_db),
    redis: Any = Depends(get_redis),
) -> SrFormat[Confirmed]:
    await check_rate_limit(redis, f"rl:promotions:confirm:{actor.uuid}", limit=120, window_seconds=60)
    return await execute(promotions.confirm(conn, actor, body, get_client_ip(request)), "진급을 확정했습니다.")
