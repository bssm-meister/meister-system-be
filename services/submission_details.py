from datetime import datetime

from asyncmy.cursors import DictCursor

from core.audit import record_audit_log
from core.database import restore_autocommit_or_close, rollback_or_close
from core.exceptions import AppException, ErrorCode
from core.security import get_client_ip
from core.storage import validate_file_path_under_root
from schemas.common import KST
from schemas.submission_details import SubmissionDetailView
from services.calculator import parse_rule_config


async def load_submission_detail(conn, actor, submission_id, request):
    await conn.autocommit(False)
    try:
        async with conn.cursor(cursor=DictCursor) as cur:
            await cur.execute(
                """SELECT s.submission_id,s.student_id,s.item_id,i.name AS item_name,
                i.scoring_type,i.rule_config,s.achieved_value,s.detail,s.description,
                s.activity_date,s.file_path,s.original_filename,s.link_url,ss.description AS status,
                s.status_code,s.approval_stage,s.granted_score,s.teacher_comment,s.version
                FROM submissions s JOIN evaluation_items i ON i.item_id=s.item_id
                JOIN students st ON st.student_id=s.student_id
                JOIN users u ON u.uuid=st.uuid
                JOIN submissions_status ss ON ss.status_code=s.status_code
                WHERE s.submission_id=%s AND COALESCE(s.is_deleted,FALSE)=FALSE
                AND COALESCE(st.is_deleted,FALSE)=FALSE AND u.is_deleted=FALSE AND u.role=0
                AND (st.retention_until IS NULL OR st.retention_until >= %s) FOR SHARE""",
                (submission_id, datetime.now(KST).date()),
            )
            row = await cur.fetchone()
            if not row:
                raise AppException(ErrorCode.SUBMISSION_NOT_FOUND)
            if row.get("rule_config") is not None:
                row["rule_config"] = parse_rule_config(row["rule_config"])
            if row["file_path"]:
                relative = row["file_path"].strip().replace("\\", "/").lstrip("/").removeprefix("uploads/")
                validate_file_path_under_root(relative)
                row["file_path"] = relative
            await cur.execute(
                """SELECT log_id,action_type,old_status_code,new_status_code,old_score,new_score,comment,created_at
                FROM submissions_logs WHERE submission_id=%s ORDER BY created_at,log_id""", (submission_id,),
            )
            logs = await cur.fetchall()
            result = SubmissionDetailView(**row, logs=logs)
        await record_audit_log(
            conn, actor=actor, action_type="SUBMISSION_DETAIL_READ", target_type="submissions",
            target_id=submission_id, ip_address=get_client_ip(request),
            details={"student_id": row["student_id"], "log_count": len(logs)}, raise_on_error=True,
        )
        await conn.commit()
        return result
    except BaseException:
        await rollback_or_close(conn)
        raise
    finally:
        await restore_autocommit_or_close(conn)
