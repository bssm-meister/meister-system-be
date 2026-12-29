from datetime import datetime

from asyncmy.cursors import DictCursor

from core.audit import record_audit_log
from core.database import restore_autocommit_or_close, rollback_or_close
from core.exceptions import AppException, ErrorCode
from core.optimistic_lock import assert_optimistic_lock
from core.security import get_client_ip
from schemas.common import KST
from schemas.submission_appeals import SubmissionAppealView


async def submit_appeal(conn, actor, submission_id, body, request):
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
            await cur.execute(
                """SELECT s.student_id,s.status_code,s.granted_score,s.version,s.activity_date,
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
            if actor.role != "student" or actor.student_id != row["student_id"]:
                raise AppException(ErrorCode.FORBIDDEN)
            if row["version"] != body.version:
                await assert_optimistic_lock(conn, "submissions", "submission_id", submission_id, body.version, 0)
            if row["status_code"] not in (3, 4):
                raise AppException(ErrorCode.CONFLICT, "인정 또는 반려 상태에서만 이의신청할 수 있습니다.")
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
                """UPDATE submissions SET appeal_reason=%s,appeal_submitted_at=UTC_TIMESTAMP(),
                status_code=6,version=version+1 WHERE submission_id=%s AND version=%s
                AND status_code IN (3,4) AND COALESCE(is_deleted,FALSE)=FALSE""",
                (body.appeal_reason, submission_id, body.version),
            )
            await assert_optimistic_lock(conn, "submissions", "submission_id", submission_id, body.version, cur.rowcount)
            await cur.execute(
                """INSERT INTO submissions_logs
                (submission_id,modifier_uuid,action_type,old_status_code,new_status_code,old_score,new_score,comment)
                VALUES (%s,%s,'APPEAL',%s,6,%s,%s,%s)""",
                (submission_id, actor.uuid, row["status_code"], row["granted_score"], row["granted_score"], body.appeal_reason),
            )
            await cur.execute("SELECT appeal_submitted_at,version FROM submissions WHERE submission_id=%s", (submission_id,))
            updated = await cur.fetchone()
            result = SubmissionAppealView(submission_id=submission_id, **updated)
        await record_audit_log(
            conn, actor=actor, action_type="SUBMISSION_APPEAL", target_type="submissions", target_id=submission_id,
            ip_address=get_client_ip(request), details={"previous_status": row["status_code"], "status_code": 6,
                "previous_version": body.version, "version": result.version}, raise_on_error=True,
        )
        await conn.commit()
        return result
    except BaseException:
        await rollback_or_close(conn)
        raise
    finally:
        await restore_autocommit_or_close(conn)
