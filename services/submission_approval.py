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
from schemas.submission_approval import StudentApprovalTotals, SubmissionApprovalView
from services.calculator import extract_fixed_item_score, to_decimal
from services.student_annual_status import load_annual_status


async def approve_submission(conn, actor, submission_id, body, request):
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
            await cur.execute("SELECT year,status FROM academic_years WHERE year_id=%s FOR SHARE", (reference["year_id"],))
            year = await cur.fetchone()
            if not year or year["status"] == "CLOSED":
                raise AppException(ErrorCode.INACTIVE_YEAR)
            if actor.role != "teacher" or actor.teachers_id is None:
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
                """SELECT s.student_id,s.status_code,s.granted_score,s.version,s.activity_date,s.data_source,s.approval_stage,
                r.grade AS scope_grade,r.`class` AS scope_class,
                COALESCE(s.activity_grade,r.grade) AS activity_grade, a.area_id,
                i.scoring_type, i.rule_config,
                COALESCE(i.max_score,a.max_score) AS max_score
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
            await authorize_submission_access(current_actor, submission_id, conn, action="approve", request=request)
            if (assignment["grade"] is None or assignment["class_no"] is None
                    or assignment["grade"] != row["scope_grade"] or assignment["class_no"] != row["scope_class"]):
                raise AppException(ErrorCode.FORBIDDEN_CLASS_ACCESS)
            if body.score > row["max_score"]:
                raise AppException(ErrorCode.INVALID_SCORE)
            fixed_score = extract_fixed_item_score(row)
            if fixed_score is not None and to_decimal(body.score) != fixed_score:
                raise AppException(ErrorCode.INVALID_SCORE)
            if row["version"] != body.version:
                await assert_optimistic_lock(conn, "submissions", "submission_id", submission_id, body.version, 0)
            if row["status_code"] not in (1, 2) or row["data_source"] != "STUDENT_SUBMISSION" or row["approval_stage"] != "SUBMITTED":
                raise AppException(ErrorCode.CONFLICT, "제출 또는 검토 중인 학생 증빙만 승인할 수 있습니다.")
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
                """UPDATE submissions SET status_code=3,approval_stage='TEACHER_CONFIRMED',granted_score=%s,teacher_comment=%s,
                reviewer_id=%s,reviewed_at=UTC_TIMESTAMP(),version=version+1
                WHERE submission_id=%s AND version=%s AND status_code IN (1,2)
                AND approval_stage='SUBMITTED' AND data_source='STUDENT_SUBMISSION'
                AND COALESCE(is_deleted,FALSE)=FALSE""",
                (body.score, body.comment, actor.teachers_id, submission_id, body.version),
            )
            await assert_optimistic_lock(conn, "submissions", "submission_id", submission_id, body.version, cur.rowcount)
            await cur.execute(
                """INSERT INTO submissions_logs
                (submission_id,modifier_uuid,action_type,old_status_code,new_status_code,old_score,new_score,comment)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                (submission_id, actor.uuid, "APPROVE",
                 row["status_code"], 3, row["granted_score"], body.score, body.comment),
            )
        totals = await load_annual_status(conn, row["student_id"], year["year"])
        area = next((item for item in totals["areas"] if item["area_id"] == row["area_id"]), None)
        if area is None:
            raise AppException(ErrorCode.CONFLICT, "학생 학년의 평가 영역 연결을 확인하세요.")
        result = SubmissionApprovalView(
            submission_id=submission_id, granted_score=float(body.score), version=body.version+1,
            student_totals=StudentApprovalTotals(student_id=row["student_id"], total_score=totals["total_score"],
                                               area_score=area["score"]),
        )
        await record_audit_log(
            conn, actor=actor, action_type="SUBMISSION_APPROVE", target_type="submissions", target_id=submission_id,
            ip_address=get_client_ip(request), details={"previous_status": row["status_code"], "status_code": 3,
                "previous_version": body.version, "version": result.version}, raise_on_error=True,
        )
        await conn.commit()
        return result
    except BaseException:
        await rollback_or_close(conn)
        raise
    finally:
        await restore_autocommit_or_close(conn)
