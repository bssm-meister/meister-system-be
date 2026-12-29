from copy import copy
from datetime import datetime

from asyncmy.cursors import DictCursor

from core.audit import record_audit_log
from core.authorization import authorize_submission_access
from core.database import restore_autocommit_or_close, rollback_or_close
from core.exceptions import AppException, ErrorCode
from core.optimistic_lock import assert_optimistic_lock
from core.security import get_client_ip
from schemas.common import KST
from schemas.submission_appeal_review import AppealReviewView


async def review_appeal(conn, actor, submission_id, body, request):
    async with conn.cursor(cursor=DictCursor) as cur:
        await cur.execute(
            """SELECT COALESCE(s.activity_year_id,a.year_id) AS year_id
            FROM submissions s JOIN evaluation_items i ON i.item_id=s.item_id
            JOIN certification_areas a ON a.area_id=i.area_id WHERE s.submission_id=%s""", (submission_id,),
        )
        reference = await cur.fetchone()
    if not reference:
        raise AppException(ErrorCode.SUBMISSION_NOT_FOUND)
    await conn.autocommit(False)
    try:
        async with conn.cursor(cursor=DictCursor) as cur:
            await cur.execute("SELECT status FROM academic_years WHERE year_id=%s FOR SHARE", (reference["year_id"],))
            year = await cur.fetchone()
            if not year or year["status"] == "CLOSED":
                raise AppException(ErrorCode.INACTIVE_YEAR)
            current_actor = actor
            assignment = None
            if actor.role == "teacher":
                if actor.teachers_id is None:
                    raise AppException(ErrorCode.FORBIDDEN_EVALUATOR)
                await cur.execute(
                    """SELECT tya.position,tya.grade,tya.`class` AS class_no
                    FROM teachers t JOIN users u ON u.uuid=t.uuid
                    LEFT JOIN teacher_yearly_assignments tya ON tya.teacher_id=t.teachers_id
                        AND tya.year_id=%s AND tya.is_active=TRUE
                    WHERE t.teachers_id=%s AND t.uuid=%s AND COALESCE(t.is_deleted,FALSE)=FALSE
                        AND u.is_deleted=FALSE AND u.role=1 FOR SHARE""",
                    (reference["year_id"], actor.teachers_id, actor.uuid),
                )
                assignment = await cur.fetchone()
                if not assignment or assignment["position"] not in ("정담임", "부담임"):
                    raise AppException(ErrorCode.FORBIDDEN_EVALUATOR)
                current_actor = copy(actor)
                current_actor.year_id = reference["year_id"]
                current_actor.position = assignment["position"]
                current_actor.grade = assignment["grade"]
                current_actor.class_no = assignment["class_no"]
            await cur.execute(
                """SELECT s.student_id,s.status_code,s.granted_score,s.version,s.activity_date,s.approval_stage,
                r.grade AS scope_grade,r.`class` AS scope_class,
                COALESCE(i.max_score,a.max_score) AS max_score,
                COALESCE(s.activity_grade,r.grade) AS activity_grade
                FROM submissions s JOIN students st ON st.student_id=s.student_id
                JOIN users u ON u.uuid=st.uuid
                JOIN evaluation_items i ON i.item_id=s.item_id JOIN certification_areas a ON a.area_id=i.area_id
                LEFT JOIN student_academic_records r ON r.student_id=s.student_id AND r.year_id=%s
                WHERE s.submission_id=%s AND COALESCE(s.is_deleted,FALSE)=FALSE
                AND COALESCE(st.is_deleted,FALSE)=FALSE AND u.is_deleted=FALSE AND u.role=0
                AND COALESCE(s.activity_year_id,a.year_id)=%s
                AND (st.retention_until IS NULL OR st.retention_until >= %s) FOR UPDATE""",
                (reference["year_id"], submission_id, reference["year_id"], datetime.now(KST).date()),
            )
            row = await cur.fetchone()
            if not row:
                raise AppException(ErrorCode.SUBMISSION_NOT_FOUND)
            await authorize_submission_access(current_actor, submission_id, conn, action="appeal_review", request=request)
            if actor.role == "teacher" and (assignment["grade"] is None or assignment["class_no"] is None
                    or assignment["grade"] != row["scope_grade"] or assignment["class_no"] != row["scope_class"]):
                raise AppException(ErrorCode.FORBIDDEN_CLASS_ACCESS)
            if row["version"] != body.version:
                await assert_optimistic_lock(conn, "submissions", "submission_id", submission_id, body.version, 0)
            if row["status_code"] != 6:
                raise AppException(ErrorCode.VALIDATION_ERROR, "접수 상태의 이의신청만 심사할 수 있습니다.")
            if row["activity_grade"] is None or (row["activity_grade"] == 3 and row["activity_date"] is None):
                raise AppException(ErrorCode.CONFLICT, "활동 학년과 평가월을 확인해야 합니다.")
            if row["activity_grade"] == 3 and 3 <= row["activity_date"].month <= 7:
                await cur.execute(
                    """SELECT is_closed FROM monthly_evaluation_closures
                    WHERE year_id=%s AND grade=3 AND eval_month=%s FOR SHARE""",
                    (reference["year_id"], row["activity_date"].month),
                )
                closure = await cur.fetchone()
                if closure and closure["is_closed"]:
                    raise AppException(ErrorCode.EVALUATION_PERIOD_CLOSED)
            if body.decision == "ACCEPTED":
                if body.final_score > row["max_score"]:
                    raise AppException(ErrorCode.INVALID_SCORE)
                status, stage, score = 3, "TEACHER_CONFIRMED", body.final_score
            else:
                await cur.execute(
                    """SELECT old_status_code,old_score FROM submissions_logs
                    WHERE submission_id=%s AND action_type='APPEAL' AND new_status_code=6
                    ORDER BY log_id DESC LIMIT 1""", (submission_id,),
                )
                before = await cur.fetchone()
                if not before or before["old_status_code"] not in (3, 4):
                    raise AppException(ErrorCode.CONFLICT, "이의신청 이전 이력을 확인할 수 없습니다.")
                status, stage, score = before["old_status_code"], row["approval_stage"], before["old_score"]
            await cur.execute(
                """UPDATE submissions SET status_code=%s,approval_stage=%s,granted_score=%s,
                   appeal_reviewer_id=%s,teacher_comment=%s,version=version+1
                WHERE submission_id=%s AND version=%s AND status_code=6 AND COALESCE(is_deleted,FALSE)=FALSE""",
                (status, stage, score, actor.teachers_id, body.review_comment, submission_id, body.version),
            )
            await assert_optimistic_lock(conn, "submissions", "submission_id", submission_id, body.version, cur.rowcount)
            await cur.execute(
                """INSERT INTO submissions_logs
                (submission_id,modifier_uuid,action_type,old_status_code,new_status_code,old_score,new_score,comment)
                VALUES (%s,%s,'APPEAL_REVIEW',6,%s,%s,%s,%s)""",
                (submission_id, actor.uuid, status, row["granted_score"], score, body.review_comment),
            )
            result = AppealReviewView(
                submission_id=submission_id, status="인정완료" if status == 3 else "반려", status_code=status,
                approval_stage=stage, granted_score=float(score) if score is not None else None,
                appeal_status=body.decision, version=body.version+1,
            )
        await record_audit_log(
            conn, actor=actor, action_type="SUBMISSION_APPEAL_REVIEW", target_type="submissions",
            target_id=submission_id, ip_address=get_client_ip(request),
            details={"decision": body.decision, "status_code": status, "version": result.version}, raise_on_error=True,
        )
        await conn.commit()
        return result
    except BaseException:
        await rollback_or_close(conn)
        raise
    finally:
        await restore_autocommit_or_close(conn)
