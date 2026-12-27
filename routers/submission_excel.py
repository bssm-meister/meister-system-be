from io import BytesIO
from typing import Any
from zipfile import BadZipFile

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from core.authorization import Actor, require_delegated_permission
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.exceptions import AppException, ErrorCode
from core.security import check_rate_limit, get_client_ip
from schemas.common import SrFormat
from services.partc_scope import academic_year
from services.submission_excel import parse_submission_excel
from services.teacher_direct_grant import grant_direct

router = APIRouter(tags=["Part B - Submissions"])
require_excel_upload = require_delegated_permission("EXCEL_UPLOAD")
ROW_ERRORS = {ErrorCode.USER_NOT_FOUND, ErrorCode.INVALID_SCORE, ErrorCode.VALIDATION_ERROR,
              ErrorCode.EVALUATION_PERIOD_CLOSED}


class ExcelGrantError(BaseModel):
    row: int
    student_id: int | None = None
    reason: str


class ExcelGrantResult(BaseModel):
    total_rows: int
    success_count: int
    error_count: int
    errors: list[ExcelGrantError]


@router.post("/submissions/excel")
async def upload_submission_excel(
    request: Request,
    file: UploadFile = File(...),
    item_id: int | None = Form(None, ge=1, le=2147483647),
    camel_item_id: int | None = Form(None, alias="itemId", ge=1, le=2147483647),
    year: int | None = Form(None, ge=1000, le=9999),
    actor: Actor = Depends(require_excel_upload),
    conn: Any = Depends(get_db), redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[ExcelGrantResult]:
    await check_rate_limit(redis, f"rl:submission-excel:{actor.uuid}", limit=10, window_seconds=60)
    if item_id is None and camel_item_id is None or item_id and camel_item_id and item_id != camel_item_id:
        raise AppException(ErrorCode.VALIDATION_ERROR)
    if not (file.filename or "").lower().endswith(".xlsx"):
        raise AppException(ErrorCode.INVALID_FILE_TYPE)
    limit = 2 * 1024 * 1024
    content = await file.read(limit + 1)
    if len(content) > limit:
        raise AppException(ErrorCode.FILE_TOO_LARGE)
    if not content.startswith(b"PK\x03\x04"):
        raise AppException(ErrorCode.INVALID_FILE_TYPE)
    try:
        valid, errors = await run_in_threadpool(parse_submission_excel, BytesIO(content), item_id or camel_item_id)
    except (BadZipFile, KeyError, ValueError, OSError) as exc:
        raise AppException(ErrorCode.INVALID_FILE_TYPE) from exc
    active = await academic_year(conn)
    if year is not None and year != active["year"]:
        raise AppException(ErrorCode.INACTIVE_YEAR)
    total = len(valid) + len(errors)
    for row_number, row in valid:
        try:
            await grant_direct(conn, actor, row, get_client_ip(request), excel_import=True,
                               expected_year_id=active["year_id"])
        except AppException as exc:
            if exc.error_code not in ROW_ERRORS:
                raise
            errors.append({"row": row_number, "student_id": row.student_id, "reason": exc.error_code.value})
    errors.sort(key=lambda error: error["row"])
    return SrFormat.ok(data=ExcelGrantResult(total_rows=total, success_count=total - len(errors),
                             error_count=len(errors), errors=[ExcelGrantError(**error) for error in errors]), message="Excel 실적 일괄 업로드가 완료되었습니다.")
