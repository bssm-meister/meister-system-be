from contextlib import aclosing
from typing import Annotated, Any

from asyncmy.errors import MySQLError
from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import TypeAdapter, ValidationError
from python_multipart.exceptions import FormParserError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.formparsers import MultiPartException
from starlette.responses import Response

from core.authorization import Actor, _require_access_credentials, get_current_user, require_admin
from core.database import get_db, get_redis
from core.exceptions import AppException, ErrorCode
from core.security import check_rate_limit, get_client_ip
from schemas.common import SrFormat
from schemas.promotions import (
    Confirmed,
    ConnectedAssignmentsRequest,
    Prepare,
    Prepared,
    Preview,
    Reassign,
    Reassigned,
    Review,
    Reviewed,
    RosterRequest,
    RosterRow,
    SourceRosterResponse,
    Uploaded,
)
from schemas.years import Year
from services import promotions
from services.promotion_roster import build_roster_template_xlsx, parse_roster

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


# FastAPI는 File/Form 선언 시 의존성보다 먼저 본문을 읽으므로 계약만 별도로 노출합니다.
YEAR_ADAPTER = TypeAdapter(Year)
MAX_ROSTER_BYTES = 50 * 1024 * 1024
UPLOAD_SCHEMA = {
    "type": "object",
    "required": ["file", "target_year"],
    "properties": {
        "file": {"type": "string", "format": "binary"},
        "target_year": YEAR_ADAPTER.json_schema(),
    },
}


async def read_roster(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(_require_access_credentials),
    redis: Any = Depends(get_redis),
) -> tuple[int, dict[str, RosterRow]]:
    async with aclosing(get_db()) as stream:
        actor = await get_current_user(request=request, credentials=credentials, conn=await anext(stream), redis=redis)
        await require_admin(actor=actor)
    await check_rate_limit(redis, f"rl:promotions:upload:{actor.uuid}", limit=6, window_seconds=60)
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "multipart/form-data":
        raise AppException(ErrorCode.VALIDATION_ERROR, "multipart/form-data 형식으로 업로드하세요.")
    try:
        form = await request.form(max_files=1, max_fields=8, max_part_size=4096)
    except StarletteHTTPException as exc:
        # Starlette converts multipart failures to HTTP 400 when an app is in scope.
        if exc.status_code != 400:
            raise
        raise AppException(ErrorCode.VALIDATION_ERROR, "반편성 업로드 형식과 필드 제한을 확인하세요.") from exc
    except (MultiPartException, FormParserError) as exc:
        raise AppException(ErrorCode.VALIDATION_ERROR, "반편성 업로드 형식과 필드 제한을 확인하세요.") from exc
    try:
        if len(form.getlist("target_year")) != 1 or len(form.getlist("file")) != 1:
            raise AppException(ErrorCode.VALIDATION_ERROR, "대상 학년도와 파일은 각각 한 번만 지정하세요.")
        try:
            year = YEAR_ADAPTER.validate_python(form.get("target_year"))
        except ValidationError as exc:
            raise AppException(ErrorCode.VALIDATION_ERROR, "대상 학년도를 확인하세요.") from exc
        file = form.get("file")
        if not isinstance(file, UploadFile) or not (file.filename or "").lower().endswith(".xlsx"):
            raise AppException(ErrorCode.INVALID_FILE_TYPE)
        if file.size is not None and file.size > MAX_ROSTER_BYTES:
            raise AppException(ErrorCode.FILE_TOO_LARGE)
        data = await file.read(MAX_ROSTER_BYTES + 1)
        if len(data) > MAX_ROSTER_BYTES:
            raise AppException(ErrorCode.FILE_TOO_LARGE)
    finally:
        await form.close()
    return year, await run_in_threadpool(parse_roster, data)


@router.post(
    "/assignments/upload",
    openapi_extra={"requestBody": {"required": True, "content": {"multipart/form-data": {"schema": UPLOAD_SCHEMA}}}},
)
async def upload(
    request: Request,
    # 파싱 완료 후에만 쓰기 연결을 얻고 세션 만료·권한 회수 여부를 재확인합니다.
    parsed: tuple[int, dict[str, RosterRow]] = Depends(read_roster),
    actor: Actor = Depends(require_admin),
    conn: Any = Depends(get_db),
) -> SrFormat[Uploaded]:
    target_year, roster = parsed
    return await execute(
        promotions.upload(conn, actor, target_year, roster, get_client_ip(request)), "반편성 명단을 적재했습니다."
    )


@router.get("/source-roster")
async def get_source_roster(
    target_year: Year | None = Query(default=None),
    actor: Actor = Depends(require_admin),
    conn: Any = Depends(get_db),
    redis: Any = Depends(get_redis),
) -> SrFormat[SourceRosterResponse]:
    await check_rate_limit(redis, f"rl:promotions:source_roster:{actor.uuid}", limit=120, window_seconds=60)
    return await execute(
        promotions.source_roster(conn, target_year), "이전 학년도 학생 명단을 조회했습니다."
    )


@router.post("/assignments/connected")
async def connected_assignments(
    request: Request,
    body: ConnectedAssignmentsRequest,
    actor: Actor = Depends(require_admin),
    conn: Any = Depends(get_db),
    redis: Any = Depends(get_redis),
) -> SrFormat[Uploaded]:
    await check_rate_limit(redis, f"rl:promotions:connected:{actor.uuid}", limit=60, window_seconds=60)
    return await execute(
        promotions.connected_upload(conn, actor, body, get_client_ip(request)),
        "연결된 진급 반편성 명단을 적재했습니다.",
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
    student_id: Annotated[int, Path(ge=1, le=2147483647)],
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


@router.get("/roster-template")
async def download_roster_template(
    actor: Actor = Depends(require_admin),
    conn: Any = Depends(get_db),
    redis: Any = Depends(get_redis),
) -> Response:
    await check_rate_limit(redis, f"rl:promotions:template:{actor.uuid}", limit=60, window_seconds=60)
    students = await promotions.template_students(conn)
    data = await run_in_threadpool(build_roster_template_xlsx, students)
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": 'attachment; filename="promotion_roster_template.xlsx"',
            "Cache-Control": "no-store",
        },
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
    return await execute(
        promotions.confirm(conn, actor, body, get_client_ip(request), redis=redis), "진급을 확정했습니다."
    )
