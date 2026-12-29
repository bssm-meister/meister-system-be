from datetime import datetime
from typing import Any

from asyncmy.cursors import DictCursor
from fastapi import APIRouter, Depends, Request

from core.authorization import Actor, authorize_student_access, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.exceptions import AppException, ErrorCode
from core.security import check_rate_limit, get_client_ip
from schemas.common import KST, SrFormat
from schemas.teacher_batch_grant import BatchGrant, BatchGrantFailure, BatchGrantView
from schemas.teacher_direct_grant import DirectGrant
from services.partc_scope import academic_year
from services.teacher_direct_grant import grant_direct
from services.volunteer_record_validation import semester_for

router = APIRouter(tags=["Part B - Submissions"])

ROW_ERRORS = {
    ErrorCode.USER_NOT_FOUND,
    ErrorCode.INVALID_SCORE,
    ErrorCode.VALIDATION_ERROR,
    ErrorCode.EVALUATION_PERIOD_CLOSED,
}


async def _resolve_student_id(conn: Any, student_uuid: str) -> int | None:
    async with conn.cursor(cursor=DictCursor) as cur:
        await cur.execute(
            "SELECT student_id FROM students WHERE uuid=%s AND COALESCE(is_deleted,FALSE)=FALSE",
            (student_uuid,),
        )
        row = await cur.fetchone()
    return int(row["student_id"]) if row else None


@router.post("/submissions/batch")
async def teacher_batch_grant(
    body: BatchGrant,
    request: Request,
    actor: Actor = Depends(require_roles("teacher")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[BatchGrantView]:
    await check_rate_limit(redis, f"rl:teacher-batch-grant:{actor.uuid}", limit=10, window_seconds=60)
    year = await academic_year(conn)
    today = datetime.now(KST).date()
    if body.activity_date is not None:
        if body.activity_date > today:
            raise AppException(ErrorCode.VALIDATION_ERROR, "미래 활동일은 지정할 수 없습니다.")
        semester_for(body.activity_date, year["year"])
    failures: list[BatchGrantFailure] = []
    if body.entries is not None:
        total = len(body.entries)
        for entry in body.entries:
            student_id = entry.student_id
            student_uuid = str(entry.student_uuid) if entry.student_uuid is not None else None
            try:
                if student_id is None and student_uuid is not None:
                    student_id = await _resolve_student_id(conn, student_uuid)
                    if student_id is None:
                        raise AppException(ErrorCode.USER_NOT_FOUND)
                entry_date = entry.activity_date if entry.activity_date is not None else body.activity_date
                if entry_date is not None:
                    if entry_date > today:
                        raise AppException(ErrorCode.VALIDATION_ERROR, "미래 활동일은 지정할 수 없습니다.")
                    semester_for(entry_date, year["year"])
                content = entry.content if entry.content is not None else body.content
                comment = entry.comment if entry.comment is not None else body.comment
                await authorize_student_access(actor, student_id, conn, action="teacher_direct_grant", request=request)
                await grant_direct(
                    conn, actor,
                    DirectGrant(
                        student_id=student_id, item_id=body.item_id, score=entry.score,
                        content=content, activity_date=entry_date,
                    ),
                    get_client_ip(request), activity_date=entry_date, comment=comment,
                    allow_temporary=False, expected_year_id=year["year_id"],
                )
            except AppException as exc:
                if exc.error_code not in ROW_ERRORS:
                    raise
                failures.append(
                    BatchGrantFailure(student_id=student_id, student_uuid=student_uuid, code=exc.error_code.value)
                )
    else:
        total = len(body.student_ids)
        for student_id in body.student_ids:
            try:
                await authorize_student_access(actor, student_id, conn, action="teacher_direct_grant", request=request)
                await grant_direct(
                    conn, actor,
                    DirectGrant(
                        student_id=student_id, item_id=body.item_id, score=body.score,
                        content=body.content, activity_date=body.activity_date,
                    ),
                    get_client_ip(request), activity_date=body.activity_date, comment=body.comment,
                    allow_temporary=False, expected_year_id=year["year_id"],
                )
            except AppException as exc:
                if exc.error_code not in ROW_ERRORS:
                    raise
                failures.append(BatchGrantFailure(student_id=student_id, code=exc.error_code.value))
    result = BatchGrantView(
        registered_count=total - len(failures),
        failed_count=len(failures),
        failed_student_ids=[failure.student_id for failure in failures if failure.student_id is not None],
        failures=failures,
    )
    return SrFormat.ok(data=result, message="다중 학생 실적 등록을 처리했습니다.")
