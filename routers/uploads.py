"""
routers/uploads.py - 파일 업로드 및 60초 1회용 다운로드 티켓 스트리밍 서빙 (STOR-01 ~ STOR-03).
모든 파일 I/O는 `core/storage.py`로 단일 위임합니다 (`BSSM-FILE-005` 준수).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile, status
from fastapi.responses import StreamingResponse

from core.audit import record_audit_log
from core.authorization import Actor, authorize_file_ownership, get_current_user
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.exceptions import AppException, ErrorCode
from core.security import (
    check_rate_limit,
    consume_download_ticket,
    create_download_ticket,
    get_client_ip,
)
from core.storage import delete_upload_files_safely, open_download_stream, save_upload_file
from schemas.auth import UploadFileResponse, UploadTicketRequest, UploadTicketResponse
from schemas.common import SrFormat

uploads_router = APIRouter(prefix="/uploads", tags=["Part A - Platform & Auth"])
_ADMIN_ONLY_UPLOAD_CATEGORIES = frozenset({"system", "exports"})
_DAILY_UPLOAD_COUNT_LIMIT = 100
_DAILY_UPLOAD_BYTES_LIMIT = 500 * 1024 * 1024  # 500MB / day / user

_LUA_CONSUME_UPLOAD_BYTES = """
local cur = tonumber(redis.call('GET', KEYS[1]) or '0')
local inc = tonumber(ARGV[1])
local lim = tonumber(ARGV[2])
local ttl_sec = tonumber(ARGV[3])
if cur + inc > lim then
    return -1
end
local nxt = redis.call('INCRBY', KEYS[1], inc)
if redis.call('TTL', KEYS[1]) < 0 then
    redis.call('EXPIRE', KEYS[1], ttl_sec)
end
return nxt
"""


@uploads_router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=SrFormat[UploadFileResponse],
)
async def upload_file(
    request: Request,
    file: UploadFile = File(..., description="업로드할 파일 (최대 50MB, 19종 확장자 및 매직바이트 검증)"),
    category: str = Form(default="submissions", description="업로드 도메인 (submissions | volunteer_plans | volunteer_records)"),
    actor: Actor = Depends(get_current_user),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[UploadFileResponse]:
    """[STOR-01] 증빙 및 서류 파일 업로드 (50MB / 19종 확장자 / 32바이트 매직바이트 / Rate Limit / 일일 쿼터 / 카테고리 RBAC 검증)."""
    await check_rate_limit(redis, f"rl:upload:{actor.uuid}", limit=10, window_seconds=60)
    await check_rate_limit(
        redis,
        f"quota:upload:count:{actor.uuid}",
        limit=_DAILY_UPLOAD_COUNT_LIMIT,
        window_seconds=86400,
    )
    daily_bytes_key = f"quota:upload:bytes:{actor.uuid}"
    current_bytes_raw = await redis.get(daily_bytes_key)
    current_bytes = int(current_bytes_raw) if current_bytes_raw is not None else 0
    if current_bytes >= _DAILY_UPLOAD_BYTES_LIMIT:
        raise AppException(ErrorCode.RATE_LIMIT_EXCEEDED, "일일 파일 업로드 용량 한도를 초과했습니다.")

    norm_category = (category or "submissions").strip().lower()
    if norm_category in _ADMIN_ONLY_UPLOAD_CATEGORIES and actor.role != "admin":
        raise AppException(ErrorCode.FORBIDDEN, "해당 카테고리에 파일을 업로드할 권한이 없습니다.")

    saved = await save_upload_file(file, category=norm_category)
    updated_bytes = await redis.eval(
        _LUA_CONSUME_UPLOAD_BYTES,
        1,
        daily_bytes_key,
        int(saved["file_size"]),
        _DAILY_UPLOAD_BYTES_LIMIT,
        86400,
    )
    if int(updated_bytes) < 0:
        await delete_upload_files_safely([str(saved["file_path"])])
        raise AppException(ErrorCode.RATE_LIMIT_EXCEEDED, "일일 파일 업로드 용량 한도를 초과했습니다.")

    await record_audit_log(
        conn,
        actor=actor,
        action_type="FILE_UPLOAD",
        target_type="uploads",
        target_id=saved["relative_path"],
        target_name=saved["original_filename"],
        ip_address=get_client_ip(request),
        details={"category": category, "file_size": saved["file_size"]},
    )

    return SrFormat.ok(
        data=UploadFileResponse(
            file_path=saved["relative_path"],
            original_filename=saved["original_filename"],
            file_size=saved["file_size"],
            content_type=saved["content_type"],
        ),
        message="파일이 성공적으로 업로드되었습니다.",
        status_code=201,
    )


@uploads_router.post(
    "/ticket",
    response_model=SrFormat[UploadTicketResponse],
)
async def issue_upload_ticket(
    req: UploadTicketRequest,
    request: Request,
    actor: Actor = Depends(get_current_user),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[UploadTicketResponse]:
    """[STOR-02] 파일 소유권 및 학급 스코프 검증 후 60초 일회용 다운로드 티켓 발급."""
    await check_rate_limit(redis, f"rl:upload_ticket:{actor.uuid}", limit=60, window_seconds=60)
    await authorize_file_ownership(actor, req.file_path, conn, request=request)

    clean_rel = req.file_path.strip().replace("\\", "/").lstrip("/")
    if clean_rel.startswith("uploads/"):
        clean_rel = clean_rel[8:]

    ticket = await create_download_ticket(
        redis,
        user_uuid=actor.uuid,
        role=actor.role,
        file_path=clean_rel,
        ttl_seconds=60,
    )
    return SrFormat.ok(
        data=UploadTicketResponse(
            ticket=ticket,
            download_url=f"/api/v2/uploads/{clean_rel}?ticket={ticket}",
            expires_in=60,
        ),
        message="다운로드 티켓이 발급되었습니다. (유효시간: 60초, 1회용)",
    )


@uploads_router.get("/{file_path:path}")
async def download_with_ticket(
    file_path: str,
    request: Request,
    ticket: str = Query(..., min_length=1, description="60초 일회용 다운로드 티켓"),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> StreamingResponse:
    """[STOR-03] IP Rate Limit + Redis Lua 원자적 1회 소비 티켓 검증 후 파일 스트리밍 다운로드."""
    await check_rate_limit(redis, f"rl:upload_download:{get_client_ip(request)}", limit=120, window_seconds=60)
    await consume_download_ticket(redis, ticket, file_path)
    return open_download_stream(file_path)
