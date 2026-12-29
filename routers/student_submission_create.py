from datetime import date, datetime
from typing import Any

from asyncmy.cursors import DictCursor
from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from pydantic import BaseModel, HttpUrl, TypeAdapter, ValidationError

from core.audit import record_audit_log
from core.authorization import Actor, ensure_not_graduated, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis, restore_autocommit_or_close, rollback_or_close
from core.exceptions import AppException, ErrorCode
from core.security import check_rate_limit, get_client_ip
from schemas.common import KST, SrFormat
from services.volunteer_record_validation import semester_for
from services.volunteer_uploads import discard_plan_attachment, save_plan_attachment

router = APIRouter(tags=["Part B - Submissions"])


class CreatedSubmission(BaseModel):
    submission_id: int
    student_id: int
    item_id: int
    detail: str
    status: str = "제출완료"
    status_code: int = 1
    approval_stage: str = "SUBMITTED"
    granted_score: float = 0
    version: int = 1
    created_at: datetime


@router.post("/submissions", status_code=201)
async def create_submission(
    request: Request,
    item_id: int = Form(..., ge=1, le=2147483647),
    detail: str = Form(..., min_length=1, max_length=200),
    activity_date: date = Form(...),
    description: str | None = Form(None, max_length=10000),
    link_url: str | None = Form(None, max_length=500),
    file: UploadFile | None = File(None),
    actor: Actor = Depends(require_roles("student")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
    achieved_value: str | None = Form(None, max_length=100),
) -> SrFormat[CreatedSubmission]:
    await check_rate_limit(redis, f"rl:submission-create:{actor.uuid}", limit=30, window_seconds=60)
    ensure_not_graduated(actor)
    if actor.student_id is None or not detail.strip() or activity_date > datetime.now(KST).date():
        raise AppException(ErrorCode.VALIDATION_ERROR)
    if link_url:
        try:
            TypeAdapter(HttpUrl).validate_python(link_url)
        except ValidationError as exc:
            raise AppException(ErrorCode.VALIDATION_ERROR, "링크 주소를 확인하세요.") from exc
    saved = None
    committed = False
    try:
        if file and file.filename:
            saved = await save_plan_attachment(file, actor, redis, category="submissions")
        await conn.autocommit(False)
        try:
            async with conn.cursor(cursor=DictCursor) as cur:
                await cur.execute("SELECT year_id,year FROM academic_years WHERE status='ACTIVE' FOR SHARE")
                year = await cur.fetchone()
                if not year:
                    raise AppException(ErrorCode.INACTIVE_YEAR)
                semester = semester_for(activity_date, year["year"])
                await cur.execute(
                    """SELECT r.grade FROM students s JOIN users u ON u.uuid=s.uuid
                    JOIN student_academic_records r ON r.student_id=s.student_id
                    WHERE s.student_id=%s AND s.uuid=%s AND r.year_id=%s
                    AND COALESCE(s.is_deleted,FALSE)=FALSE AND u.is_deleted=FALSE
                    AND r.record_status NOT IN ('TRANSFERRED_OUT','DROPPED_OUT','LEAVE') FOR SHARE""",
                    (actor.student_id, actor.uuid, year["year_id"]),
                )
                record = await cur.fetchone()
                if not record:
                    raise AppException(ErrorCode.FORBIDDEN)
                await cur.execute(
                    """SELECT i.is_active,i.is_temporary,i.requires_evidence,
                    i.scoring_type,i.name,a.name AS area_name,
                    COALESCE(i.target_grade,0) AS target_grade,a.grade AS area_grade
                    FROM evaluation_items i JOIN certification_areas a ON a.area_id=i.area_id
                    WHERE i.item_id=%s AND a.year_id=%s FOR SHARE""",
                    (item_id, year["year_id"]),
                )
                item = await cur.fetchone()
                if not item or not item["is_active"] or item["is_temporary"]:
                    raise AppException(ErrorCode.NOT_FOUND)
                if item.get("scoring_type") == 4 or (
                    item.get("area_name") == "인성/직업의식" and "봉사" in str(item.get("name") or "")
                ):
                    raise AppException(
                        ErrorCode.FORBIDDEN,
                        "봉사활동은 1365 및 NEIS 연계로 반영되므로 학생 직접 신청이 비활성화되었습니다.",
                    )
                if str(item.get("area_name") or "").replace(" ", "") == "직업기초능력":
                    raise AppException(
                        ErrorCode.FORBIDDEN,
                        "직업기초능력 영역은 학교·교육청 평가로 반영되므로 학생 직접 제출 대상이 아닙니다.",
                    )
                if item["target_grade"] not in (0, record["grade"]) or item["area_grade"] not in (0, record["grade"]):
                    raise AppException(ErrorCode.VALIDATION_ERROR)
                if item["requires_evidence"] and not (saved or link_url):
                    raise AppException(ErrorCode.VALIDATION_ERROR, "증빙 파일 또는 링크가 필요합니다.")
                if record["grade"] == 3 and 3 <= activity_date.month <= 7:
                    await cur.execute(
                        "SELECT is_closed FROM monthly_evaluation_closures WHERE year_id=%s AND grade=3 AND eval_month=%s FOR SHARE",
                        (year["year_id"], activity_date.month),
                    )
                    closure = await cur.fetchone()
                    if closure and closure["is_closed"]:
                        raise AppException(ErrorCode.EVALUATION_PERIOD_CLOSED)
                clean_achieved = achieved_value.strip() or None if isinstance(achieved_value, str) else None
                await cur.execute(
                    """INSERT INTO submissions
                    (student_id,item_id,activity_year_id,activity_grade,activity_semester,activity_date,detail,
                    achieved_value,description,link_url,file_path,original_filename,status_code,granted_score,data_source,approval_stage)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,1,0,'STUDENT_SUBMISSION','SUBMITTED')""",
                    (actor.student_id, item_id, year["year_id"], record["grade"], semester, activity_date,
                     detail.strip(), clean_achieved, description, link_url, saved["file_path"] if saved else None,
                     saved["original_filename"] if saved else None),
                )
                submission_id = cur.lastrowid
                await cur.execute(
                    """INSERT INTO submissions_logs(submission_id,modifier_uuid,action_type,new_status_code,new_score)
                    VALUES (%s,%s,'SUBMIT',1,0)""", (submission_id, actor.uuid),
                )
            await record_audit_log(
                conn, actor=actor, action_type="SUBMISSION_CREATE", target_type="submissions",
                target_id=submission_id, ip_address=get_client_ip(request),
                details={"student_id": actor.student_id, "item_id": item_id}, raise_on_error=True,
            )
            await conn.commit()
            committed = True
        except BaseException:
            await rollback_or_close(conn)
            raise
        finally:
            await restore_autocommit_or_close(conn)
    finally:
        if saved and not committed:
            await discard_plan_attachment(saved, actor, redis)
    result = CreatedSubmission(submission_id=submission_id, student_id=actor.student_id, item_id=item_id,
                               detail=detail.strip(), created_at=datetime.now(KST))
    return SrFormat.ok(data=result, status_code=201, message="증빙 자료가 성공적으로 제출되었습니다.")
