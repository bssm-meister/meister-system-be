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
from schemas.submission_scores import SubmissionScoreView


async def update_submission_score(conn, actor, submission_id, body, request):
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
                    raise AppException(ErrorCode.FORBIDDEN)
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
                if not assignment:
                    raise AppException(ErrorCode.FORBIDDEN)
                current_actor = copy(actor)
                current_actor.year_id = reference["year_id"]
                current_actor.position = assignment["position"] or "일반교사"
                current_actor.grade = assignment["grade"]
                current_actor.class_no = assignment["class_no"]
            await cur.execute(
                """SELECT s.student_id,s.status_code,s.granted_score,s.version,s.activity_date,s.data_source,
                s.registered_by_uuid,s.reviewer_id,s.approval_stage,i.max_score AS item_max_score,a.max_score AS area_max_score,
                r.grade AS scope_grade,r.`class` AS scope_class,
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
            await authorize_submission_access(current_actor, submission_id, conn, action="score_modify", request=request)
            if actor.role not in ("teacher", "admin"):
                raise AppException(ErrorCode.FORBIDDEN)
            if (actor.role == "teacher"
                    and row["registered_by_uuid"] != actor.uuid and row["reviewer_id"] != actor.teachers_id
                    and (assignment["position"] not in ("정담임", "부담임")
                         or assignment["grade"] is None or assignment["class_no"] is None
                         or assignment["grade"] != row["scope_grade"]
                         or assignment["class_no"] != row["scope_class"])):
                raise AppException(ErrorCode.FORBIDDEN_CLASS_ACCESS)
            if row["version"] != body.version:
                await assert_optimistic_lock(conn, "submissions", "submission_id", submission_id, body.version, 0)
            if row["status_code"] != 3 or row["approval_stage"] != "TEACHER_CONFIRMED":
                raise AppException(ErrorCode.CONFLICT, "확인 평가 인정 상태의 점수만 수정할 수 있습니다.")
            if actor.role == "admin":
                grantor = None
                if row["data_source"] == "TEACHER_DIRECT" and row["registered_by_uuid"]:
                    await cur.execute("""SELECT COALESCE(t.is_deleted,FALSE) OR COALESCE(u.is_deleted,FALSE) AS is_deleted
                FROM teachers t LEFT JOIN users u ON u.uuid=t.uuid WHERE t.uuid=%s FOR SHARE""", (row["registered_by_uuid"],))
                    grantor = await cur.fetchone()
                elif row["data_source"] != "TEACHER_DIRECT" and row["reviewer_id"] is not None:
                    await cur.execute("""SELECT COALESCE(t.is_deleted,FALSE) OR COALESCE(u.is_deleted,FALSE) AS is_deleted
                FROM teachers t LEFT JOIN users u ON u.uuid=t.uuid WHERE t.teachers_id=%s FOR SHARE""", (row["reviewer_id"],))
                    grantor = await cur.fetchone()
                if grantor is not None and not grantor["is_deleted"]:
                    raise AppException(ErrorCode.FORBIDDEN, "유효한 부여·승인 교사가 있는 건은 관리자에게 이관되지 않았습니다.")
            cap = row["item_max_score"] if row["item_max_score"] is not None else row["area_max_score"]
            if body.score > cap:
                raise AppException(ErrorCode.INVALID_SCORE)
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
            await cur.execute(
                """UPDATE submissions SET granted_score=%s,version=version+1
                WHERE submission_id=%s AND version=%s AND status_code=3 AND approval_stage='TEACHER_CONFIRMED'
                AND COALESCE(is_deleted,FALSE)=FALSE""", (body.score, submission_id, body.version),
            )
            await assert_optimistic_lock(conn, "submissions", "submission_id", submission_id, body.version, cur.rowcount)
            await cur.execute(
                """INSERT INTO submissions_logs
                (submission_id,modifier_uuid,action_type,old_status_code,new_status_code,old_score,new_score,comment)
                VALUES (%s,%s,'SCORE_MODIFY',3,3,%s,%s,%s)""",
                (submission_id, actor.uuid, row["granted_score"], body.score, body.reason),
            )
            result = SubmissionScoreView(submission_id=submission_id,old_score=row["granted_score"],
                                         new_score=body.score,version=body.version+1)
        await record_audit_log(
            conn, actor=actor, action_type="SCORE_MODIFY", target_type="submissions", target_id=submission_id,
            ip_address=get_client_ip(request), details={"old_score": str(row["granted_score"]), "new_score": str(body.score),
                "previous_version": body.version, "version": result.version}, raise_on_error=True,
        )
        await conn.commit()
        return result
    except BaseException:
        await rollback_or_close(conn)
        raise
    finally:
        await restore_autocommit_or_close(conn)
