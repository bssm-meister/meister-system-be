from typing import Any

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile

from core.authorization import Actor, require_delegated_permission, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.exceptions import AppException, ErrorCode
from core.security import check_rate_limit, get_client_ip
from schemas.common import SrFormat
from schemas.neis_excel import (
    AttendanceConfirm,
    AttendanceConfirmResult,
    AttendancePreview,
    AttendanceRecordView,
    GradeImportConfirm,
    GradeImportResult,
    GradePreview,
)
from services import neis_attendance, neis_grades
from services.neis_excel_parser import MAX_NEIS_EXCEL_BYTES

router = APIRouter(tags=["Part B - NEIS Excel"])
require_excel_upload = require_delegated_permission("EXCEL_UPLOAD")


async def _read_xlsx_upload(file: UploadFile) -> bytes:
    if not (file.filename or "").lower().endswith(".xlsx"):
        raise AppException(ErrorCode.INVALID_FILE_TYPE)
    content = await file.read(MAX_NEIS_EXCEL_BYTES + 1)
    if len(content) > MAX_NEIS_EXCEL_BYTES:
        raise AppException(ErrorCode.FILE_TOO_LARGE)
    if not content.startswith(b"PK\x03\x04"):
        raise AppException(ErrorCode.INVALID_FILE_TYPE)
    return content


@router.post("/attendance/neis/preview", response_model=SrFormat[AttendancePreview])
async def preview_neis_attendance(
    file: UploadFile = File(...),
    semester: int = Form(1, ge=1, le=2),
    year: int | None = Form(None, ge=1000, le=9999),
    actor: Actor = Depends(require_excel_upload),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[AttendancePreview]:
    await check_rate_limit(redis, f"rl:neis-att-preview:{actor.uuid}", limit=20, window_seconds=60)
    data = await _read_xlsx_upload(file)
    result = await neis_attendance.preview_attendance(conn, actor, redis, data, semester=semester, year=year)
    return SrFormat.ok(data=result, message="NEIS 출결상황 미리보기를 생성했습니다.")


@router.post("/attendance/neis/confirm", response_model=SrFormat[AttendanceConfirmResult])
async def confirm_neis_attendance(
    body: AttendanceConfirm,
    request: Request,
    actor: Actor = Depends(require_excel_upload),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[AttendanceConfirmResult]:
    await check_rate_limit(redis, f"rl:neis-att-confirm:{actor.uuid}", limit=10, window_seconds=60)
    result = await neis_attendance.confirm_attendance(conn, actor, redis, body, get_client_ip(request))
    return SrFormat.ok(data=result, message="NEIS 출결상황 반영이 완료되었습니다.")


@router.get("/attendance", response_model=SrFormat[list[AttendanceRecordView]])
async def get_attendance(
    request: Request,
    year: int | None = Query(default=None, ge=1000, le=9999),
    semester: int | None = Query(default=None, ge=1, le=2),
    grade: int | None = Query(default=None, ge=1, le=3),
    class_no: int | None = Query(default=None, ge=1, le=127),
    student_id: int | None = Query(default=None, ge=1, le=2147483647),
    actor: Actor = Depends(require_roles("student", "teacher", "admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[list[AttendanceRecordView]]:
    await check_rate_limit(redis, f"rl:attendance-read:{actor.uuid}", limit=120, window_seconds=60)
    rows = await neis_attendance.list_attendance(
        conn,
        actor,
        year=year,
        semester=semester,
        grade=grade,
        class_no=class_no,
        student_id=student_id,
        request=request,
    )
    return SrFormat.ok(data=rows, message="출결 현황을 조회했습니다.")


@router.post("/submissions/neis-grade/preview", response_model=SrFormat[GradePreview])
async def preview_neis_grades(
    file: UploadFile = File(...),
    year: int | None = Form(None, ge=1000, le=9999),
    actor: Actor = Depends(require_excel_upload),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[GradePreview]:
    await check_rate_limit(redis, f"rl:neis-grade-preview:{actor.uuid}", limit=20, window_seconds=60)
    data = await _read_xlsx_upload(file)
    result = await neis_grades.preview_grades(conn, actor, redis, data, year=year, filename=file.filename)
    return SrFormat.ok(data=result, message="NEIS 성적 종합일람표 미리보기를 생성했습니다.")


@router.post("/submissions/neis-grade/confirm", response_model=SrFormat[GradeImportResult])
async def confirm_neis_grades(
    body: GradeImportConfirm,
    request: Request,
    actor: Actor = Depends(require_excel_upload),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[GradeImportResult]:
    await check_rate_limit(redis, f"rl:neis-grade-confirm:{actor.uuid}", limit=10, window_seconds=60)
    result = await neis_grades.confirm_grades(conn, actor, redis, body, get_client_ip(request))
    return SrFormat.ok(data=result, message="NEIS 성적 기반 실적 반영이 완료되었습니다.")
