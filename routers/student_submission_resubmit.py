from datetime import date, datetime
from pathlib import PurePosixPath
from typing import Any

from asyncmy.cursors import DictCursor
from fastapi import APIRouter, Depends, Path, Request
from pydantic import BaseModel, Field, HttpUrl, TypeAdapter, ValidationError, field_validator
from starlette.datastructures import UploadFile

from core.audit import record_audit_log
from core.authorization import Actor, authorize_file_ownership, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis, restore_autocommit_or_close, rollback_or_close
from core.exceptions import AppException, ErrorCode
from core.optimistic_lock import assert_optimistic_lock
from core.security import check_rate_limit, get_client_ip
from schemas.common import KST, SrFormat, StrictBaseModel
from services.volunteer_record_validation import semester_for
from services.volunteer_uploads import discard_plan_attachment, save_plan_attachment

router = APIRouter(tags=["Part B - Submissions"])


class ResubmitRequest(StrictBaseModel):
    version: int = Field(ge=1)
    content: str | None = Field(default=None, max_length=10000)
    detail: str | None = Field(default=None, min_length=1, max_length=200)
    activity_date: date | None = None
    link_url: str | None = Field(default=None, max_length=500)
    file_path: str | None = Field(default=None, min_length=1, max_length=500)
    original_filename: str | None = Field(default=None, max_length=255)

    @field_validator("detail")
    @classmethod
    def validate_detail(cls, value):
        if value is not None and not value.strip():
            raise ValueError("활동명을 입력하세요.")
        return value.strip() if value else value

    @field_validator("link_url")
    @classmethod
    def validate_url(cls, value):
        if value:
            TypeAdapter(HttpUrl).validate_python(value)
        return value


class ResubmitView(BaseModel):
    submission_id: int
    status: str = "제출완료"
    status_code: int = 1
    approval_stage: str = "SUBMITTED"
    version: int
    updated_at: datetime


async def resubmit(
    body: ResubmitRequest,
    request: Request,
    submission_id: int = Path(ge=1, le=2147483647),
    actor: Actor = Depends(require_roles("student")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
    *, uploaded_file: UploadFile | None = None,
) -> SrFormat[ResubmitView]:
    if actor.student_id is None:
        raise AppException(ErrorCode.FORBIDDEN)
    if body.file_path:
        path = body.file_path.strip().replace("\\", "/").lstrip("/").removeprefix("uploads/")
        parts = PurePosixPath(path).parts
        if not parts or parts[0] != "submissions" or ".." in parts:
            raise AppException(ErrorCode.FORBIDDEN, "제출물 증빙 파일만 사용할 수 있습니다.")
        await authorize_file_ownership(actor, body.file_path, conn, request=request)
    saved = None
    committed = False
    try:
        if uploaded_file and uploaded_file.filename:
            saved = await save_plan_attachment(uploaded_file, actor, redis, category="submissions")
        await conn.autocommit(False)
        result = await _resubmit_transaction(body, request, submission_id, actor, conn, saved)
        committed = True
        return result
    finally:
        if saved and not committed:
            await discard_plan_attachment(saved, actor, redis)


async def _resubmit_transaction(body, request, submission_id, actor, conn, saved):
    try:
        async with conn.cursor(cursor=DictCursor) as cur:
            await cur.execute(
                """SELECT COALESCE(s.activity_year_id,a.year_id) AS year_id
                FROM submissions s JOIN evaluation_items i ON i.item_id=s.item_id
                JOIN certification_areas a ON a.area_id=i.area_id
                WHERE s.submission_id=%s AND COALESCE(s.is_deleted,FALSE)=FALSE""", (submission_id,),
            )
            reference = await cur.fetchone()
            if not reference:
                raise AppException(ErrorCode.SUBMISSION_NOT_FOUND)
            await cur.execute("SELECT year,status FROM academic_years WHERE year_id=%s FOR SHARE", (reference["year_id"],))
            year = await cur.fetchone()
            if not year or year["status"] == "CLOSED":
                raise AppException(ErrorCode.INACTIVE_YEAR)
            await cur.execute(
                """SELECT s.student_id,s.status_code,s.approval_stage,s.data_source,s.version,s.granted_score,
                s.activity_date,COALESCE(s.activity_grade,r.grade) AS grade
                FROM submissions s JOIN students st ON st.student_id=s.student_id
                JOIN users u ON u.uuid=st.uuid
                LEFT JOIN student_academic_records r ON r.student_id=s.student_id AND r.year_id=%s
                WHERE s.submission_id=%s AND COALESCE(s.is_deleted,FALSE)=FALSE
                AND COALESCE(st.is_deleted,FALSE)=FALSE AND u.is_deleted=FALSE AND u.role=0
                AND st.enrollment_status IN ('ENROLLED','RETAINED')
                AND (r.record_status IN ('ACTIVE','RETAINED','TRANSFERRED_IN')
                     OR (r.record_status='PROMOTED' AND %s='GRACE_PERIOD'))
                AND (st.retention_until IS NULL OR st.retention_until >= %s) FOR UPDATE""",
                (reference["year_id"], submission_id, year["status"], datetime.now(KST).date()),
            )
            row = await cur.fetchone()
            if not row:
                raise AppException(ErrorCode.SUBMISSION_NOT_FOUND)
            if row["student_id"] != actor.student_id:
                raise AppException(ErrorCode.FORBIDDEN)
            if row["version"] != body.version:
                await assert_optimistic_lock(conn, "submissions", "submission_id", submission_id, body.version, 0)
            if (row["status_code"] not in (4, 5) or row["approval_stage"] != "REJECTED"
                    or row["data_source"] != "STUDENT_SUBMISSION"):
                raise AppException(ErrorCode.CONFLICT, "반려 또는 보완 요청된 학생 제출물만 재제출할 수 있습니다.")
            if row["grade"] is None or (row["grade"] == 3 and row["activity_date"] is None):
                raise AppException(ErrorCode.CONFLICT, "활동 학년과 평가월을 확인하세요.")
            changed_date = body.activity_date
            if changed_date and changed_date > datetime.now(KST).date():
                raise AppException(ErrorCode.VALIDATION_ERROR, "미래 활동일은 지정할 수 없습니다.")
            semester = semester_for(changed_date, year["year"]) if changed_date else None
            dates = {day for day in (row["activity_date"], changed_date) if day is not None}
            if row["grade"] == 3:
                for day in sorted(dates):
                    if 3 <= day.month <= 7:
                        await cur.execute(
                            "SELECT is_closed FROM monthly_evaluation_closures WHERE year_id=%s AND grade=3 AND eval_month=%s FOR SHARE",
                            (reference["year_id"], day.month),
                        )
                        closure = await cur.fetchone()
                        if closure and closure["is_closed"]:
                            raise AppException(ErrorCode.EVALUATION_PERIOD_CLOSED)
            await cur.execute(
                """UPDATE submissions SET description=COALESCE(%s,description),file_path=COALESCE(%s,file_path),
                original_filename=CASE WHEN %s IS NULL THEN original_filename ELSE %s END,
                detail=COALESCE(%s,detail),activity_date=COALESCE(%s,activity_date),
                activity_semester=COALESCE(%s,activity_semester),link_url=COALESCE(%s,link_url),
                status_code=1,approval_stage='SUBMITTED',granted_score=0,version=version+1
                WHERE submission_id=%s AND version=%s AND status_code IN (4,5)
                AND approval_stage='REJECTED' AND COALESCE(is_deleted,FALSE)=FALSE""",
                (body.content, saved["file_path"] if saved else body.file_path,
                 saved["file_path"] if saved else body.file_path,
                 saved["original_filename"] if saved else body.original_filename,
                 body.detail, changed_date, semester, body.link_url, submission_id, body.version),
            )
            await assert_optimistic_lock(conn, "submissions", "submission_id", submission_id, body.version, cur.rowcount)
            await cur.execute(
                """INSERT INTO submissions_logs(submission_id,modifier_uuid,action_type,old_status_code,
                new_status_code,old_score,new_score,comment) VALUES (%s,%s,'RESUBMIT',%s,1,%s,0,%s)""",
                (submission_id, actor.uuid, row["status_code"], row["granted_score"], body.content),
            )
        await record_audit_log(
            conn, actor=actor, action_type="SUBMISSION_RESUBMIT", target_type="submissions",
            target_id=submission_id, ip_address=get_client_ip(request),
            details={"previous_status": row["status_code"], "version": body.version + 1}, raise_on_error=True,
        )
        await conn.commit()
    except BaseException:
        await rollback_or_close(conn)
        raise
    finally:
        await restore_autocommit_or_close(conn)
    return SrFormat.ok(data=ResubmitView(submission_id=submission_id, version=body.version + 1,
                                         updated_at=datetime.now(KST)), message="증빙이 성공적으로 보완 재제출되었습니다.")


@router.post(
    "/submissions/{submission_id}/resubmit",
    response_model=SrFormat[ResubmitView],
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {"schema": ResubmitRequest.model_json_schema()},
                "multipart/form-data": {"schema": {
                    "type": "object", "required": ["version"],
                    "properties": {
                        "version": {"type": "integer", "minimum": 1},
                        "detail": {"type": "string", "maxLength": 200},
                        "activity_date": {"type": "string", "format": "date"},
                        "description": {"type": "string", "maxLength": 10000},
                        "link_url": {"type": "string", "maxLength": 500},
                        "file": {"type": "string", "format": "binary"},
                    },
                }},
            },
        },
    },
)
async def resubmit_endpoint(
    request: Request,
    submission_id: int = Path(ge=1, le=2147483647),
    actor: Actor = Depends(require_roles("student")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[ResubmitView]:
    await check_rate_limit(redis, f"rl:submission-resubmit:{actor.uuid}", limit=30, window_seconds=60)
    content_type = request.headers.get("content-type", "").split(";", 1)[0].lower()
    if content_type == "application/json":
        try:
            body = ResubmitRequest.model_validate(await request.json())
        except (ValueError, ValidationError) as exc:
            raise AppException(ErrorCode.VALIDATION_ERROR, "재제출 입력값을 확인하세요.") from exc
        return await resubmit(body, request, submission_id, actor, conn, redis)
    if content_type == "multipart/form-data":
        async with request.form(max_files=1, max_fields=8, max_part_size=64 * 1024) as form:
            allowed = {"version", "description", "content", "detail", "activity_date", "link_url", "file"}
            keys = [key for key, _ in form.multi_items()]
            if any(key not in allowed for key in keys) or len(keys) != len(set(keys)):
                raise AppException(ErrorCode.VALIDATION_ERROR, "재제출 입력 항목을 확인하세요.")
            file = form.get("file")
            if file is not None and not isinstance(file, UploadFile):
                raise AppException(ErrorCode.VALIDATION_ERROR, "파일 형식을 확인하세요.")
            try:
                body = ResubmitRequest.model_validate({
                    "version": form.get("version"),
                    "content": form.get("description") or form.get("content"),
                    "detail": form.get("detail"),
                    "activity_date": form.get("activity_date"),
                    "link_url": form.get("link_url"),
                })
            except ValidationError as exc:
                raise AppException(ErrorCode.VALIDATION_ERROR, "재제출 입력값을 확인하세요.") from exc
            return await resubmit(body, request, submission_id, actor, conn, redis, uploaded_file=file)
    raise AppException(ErrorCode.VALIDATION_ERROR, "지원하지 않는 요청 형식입니다.")
