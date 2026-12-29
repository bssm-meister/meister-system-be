from datetime import datetime

from asyncmy.cursors import DictCursor

from core.audit import record_audit_log
from core.authorization import HOMEROOM_POSITIONS
from core.database import restore_autocommit_or_close, rollback_or_close
from core.exceptions import AppException, ErrorCode
from schemas.common import KST
from schemas.teacher_direct_grant import DirectGrantView
from services.calculator import extract_fixed_item_score, to_decimal
from services.volunteer_record_validation import semester_for


async def grant_direct(
    conn, actor, body, ip_address, *, activity_date=None, comment=None, allow_temporary=True, expected_year_id=None, excel_import=False,
):
    if excel_import:
        if actor.role != "admin" and not (
            actor.role == "teacher"
            and actor.teachers_id is not None
            and (
                getattr(actor, "position", None) in HOMEROOM_POSITIONS
                or "EXCEL_UPLOAD" in getattr(actor, "delegated_permissions", ())
            )
        ):
            raise AppException(ErrorCode.FORBIDDEN)
        allow_temporary = False
    elif actor.role != "teacher" or actor.teachers_id is None:
        raise AppException(ErrorCode.FORBIDDEN)
    today = datetime.now(KST).date()
    day = activity_date or today
    if day > today:
        raise AppException(ErrorCode.VALIDATION_ERROR, "미래 활동일은 지정할 수 없습니다.")
    await conn.autocommit(False)
    try:
        async with conn.cursor(cursor=DictCursor) as cur:
            await cur.execute("SELECT year_id,year FROM academic_years WHERE status='ACTIVE' FOR SHARE")
            year = await cur.fetchone()
            if year is None or (expected_year_id is not None and year["year_id"] != expected_year_id):
                raise AppException(ErrorCode.INACTIVE_YEAR)
            year_id = year["year_id"]
            if activity_date is not None:
                semester_for(activity_date, year["year"])
            await cur.execute(
                """SELECT i.is_active,i.is_temporary,i.is_consumed,i.created_by_teacher_id,
                          i.scoring_type,i.rule_config,
                          COALESCE(i.target_grade,0) AS target_grade,a.grade AS area_grade,
                          COALESCE(i.max_score,a.max_score) AS max_score
                FROM evaluation_items i JOIN certification_areas a ON a.area_id=i.area_id
                WHERE i.item_id=%s AND a.year_id=%s FOR UPDATE""",
                (body.item_id, year_id),
            )
            item = await cur.fetchone()
            if item is None or not item["is_active"]:
                raise AppException(ErrorCode.NOT_FOUND)
            if item["is_temporary"]:
                if not allow_temporary:
                    raise AppException(ErrorCode.CONFLICT, "일회용 임시 항목은 다중 부여에 사용할 수 없습니다.")
                if item["created_by_teacher_id"] != actor.teachers_id:
                    raise AppException(ErrorCode.FORBIDDEN)
                if item["is_consumed"]:
                    raise AppException(ErrorCode.TEMPORARY_ITEM_CONSUMED)
            if body.score > item["max_score"]:
                raise AppException(ErrorCode.INVALID_SCORE)
            if not excel_import and not item["is_temporary"]:
                fixed_score = extract_fixed_item_score(item)
                if fixed_score is not None and to_decimal(body.score) != fixed_score:
                    raise AppException(ErrorCode.INVALID_SCORE)
            await cur.execute(
                """SELECT r.grade FROM students s JOIN student_academic_records r ON s.student_id=r.student_id
                JOIN users u ON u.uuid=s.uuid
                WHERE s.student_id=%s AND r.year_id=%s AND COALESCE(s.is_deleted,FALSE)=FALSE
                  AND u.is_deleted=FALSE AND u.role=0
                  AND s.enrollment_status IN ('ENROLLED','RETAINED')
                  AND (s.retention_until IS NULL OR s.retention_until >= %s)
                  AND r.record_status IN ('ACTIVE','RETAINED','TRANSFERRED_IN') FOR SHARE""",
                (body.student_id, year_id, today),
            )
            record = await cur.fetchone()
            if record is None:
                raise AppException(ErrorCode.USER_NOT_FOUND)
            grade = record["grade"]
            if item["target_grade"] not in (0, grade) or item["area_grade"] not in (0, grade):
                raise AppException(ErrorCode.VALIDATION_ERROR, "평가 항목의 대상 학년이 일치하지 않습니다.")
            if grade == 3 and 3 <= day.month <= 7:
                await cur.execute(
                    """SELECT is_closed FROM monthly_evaluation_closures
                    WHERE year_id=%s AND grade=3 AND eval_month=%s FOR SHARE""",
                    (year_id, day.month),
                )
                closure = await cur.fetchone()
                if closure and closure["is_closed"]:
                    raise AppException(ErrorCode.EVALUATION_PERIOD_CLOSED)
            if item["is_temporary"]:
                await cur.execute(
                    "UPDATE evaluation_items SET is_consumed=TRUE WHERE item_id=%s AND is_consumed=FALSE",
                    (body.item_id,),
                )
                if cur.rowcount != 1:
                    raise AppException(ErrorCode.TEMPORARY_ITEM_CONSUMED)
            semester = semester_for(day, year["year"])
            await cur.execute(
                """INSERT INTO submissions
                (student_id,item_id,activity_year_id,activity_grade,activity_semester,activity_date,detail,status_code,granted_score,
                 reviewer_id,reviewed_at,registered_by_uuid,teacher_comment,data_source,approval_stage)
                VALUES (%s,%s,%s,%s,%s,%s,%s,3,%s,%s,UTC_TIMESTAMP(),%s,%s,'TEACHER_DIRECT','TEACHER_CONFIRMED')""",
                (body.student_id, body.item_id, year_id, grade, semester, day, body.content, body.score,
                 actor.teachers_id, actor.uuid, comment),
            )
            submission_id = cur.lastrowid
            await cur.execute(
                """INSERT INTO submissions_logs
                (submission_id,modifier_uuid,action_type,new_status_code,new_score,comment)
                VALUES (%s,%s,'TEACHER_DIRECT',3,%s,%s)""",
                (submission_id, actor.uuid, body.score, comment or body.content),
            )
        await record_audit_log(
            conn, actor=actor, action_type="SUBMISSION_EXCEL_GRANT" if excel_import else "SUBMISSION_DIRECT_GRANT", target_type="submissions",
            target_id=submission_id, ip_address=ip_address, details={"student_id": body.student_id,
                "item_id": body.item_id, "year_id": year_id, "score": str(body.score)}, raise_on_error=True,
        )
        await conn.commit()
        return DirectGrantView(submission_id=submission_id, student_id=body.student_id, score=float(body.score))
    except BaseException:
        await rollback_or_close(conn)
        raise
    finally:
        await restore_autocommit_or_close(conn)
