from datetime import datetime

from asyncmy.cursors import DictCursor

from core.audit import record_audit_log
from core.authorization import authorize_submission_access
from core.database import restore_autocommit_or_close, rollback_or_close
from core.exceptions import AppException, ErrorCode
from core.optimistic_lock import assert_optimistic_lock
from core.security import get_client_ip
from schemas.common import KST


async def delete_submission(conn, actor, submission_id, version, request):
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
                """SELECT s.student_id,s.status_code,s.granted_score,s.version,s.activity_date,s.data_source,s.registered_by_uuid,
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
            if actor.role == "student" and row["data_source"] != "STUDENT_SUBMISSION":
                raise AppException(ErrorCode.FORBIDDEN)
            await authorize_submission_access(actor, submission_id, conn, action="delete", request=request)
            if row["version"] != version:
                await assert_optimistic_lock(conn, "submissions", "submission_id", submission_id, version, 0)
            if actor.role == "admin" and row["data_source"] == "TEACHER_DIRECT" and row["registered_by_uuid"]:
                await cur.execute("""SELECT COALESCE(t.is_deleted,FALSE) OR COALESCE(u.is_deleted,FALSE) AS is_deleted
                FROM teachers t LEFT JOIN users u ON u.uuid=t.uuid WHERE t.uuid=%s FOR SHARE""", (row["registered_by_uuid"],))
                grantor = await cur.fetchone()
                if grantor is not None and not grantor["is_deleted"]:
                    raise AppException(ErrorCode.FORBIDDEN, "부여 교사에게 삭제 권한이 있으며 관리자에게 이관되지 않았습니다.")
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
                """UPDATE submissions SET is_deleted=TRUE,version=version+1
                WHERE submission_id=%s AND version=%s AND COALESCE(is_deleted,FALSE)=FALSE""",
                (submission_id, version),
            )
            await assert_optimistic_lock(conn, "submissions", "submission_id", submission_id, version, cur.rowcount)
            await cur.execute(
                """INSERT INTO submissions_logs
                (submission_id,modifier_uuid,action_type,old_status_code,new_status_code,old_score,new_score,comment)
                VALUES (%s,%s,'DELETE',%s,%s,%s,%s,%s)""",
                (submission_id, actor.uuid, row["status_code"], row["status_code"], row["granted_score"],
                 row["granted_score"], "소프트 삭제"),
            )
        await record_audit_log(
            conn, actor=actor, action_type="SUBMISSION_DELETE", target_type="submissions", target_id=submission_id,
            ip_address=get_client_ip(request), details={"status_code": row["status_code"], "is_deleted": True,
                "previous_version": version, "version": version+1}, raise_on_error=True,
        )
        await conn.commit()
        return
    except BaseException:
        await rollback_or_close(conn)
        raise
    finally:
        await restore_autocommit_or_close(conn)
