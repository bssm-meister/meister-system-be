from datetime import datetime
from urllib.parse import quote

from asyncmy.cursors import DictCursor

from core.audit import record_audit_log
from core.database import restore_autocommit_or_close, rollback_or_close
from core.exceptions import AppException, ErrorCode
from core.security import create_download_ticket, get_client_ip
from core.storage import validate_file_path_under_root
from schemas.auth import UploadTicketResponse
from schemas.common import KST


async def issue_submission_ticket(conn, redis, actor, submission_id, request):
    await conn.autocommit(False)
    try:
        async with conn.cursor(cursor=DictCursor) as cur:
            await cur.execute(
                """SELECT s.file_path FROM submissions s JOIN students st ON st.student_id=s.student_id
                JOIN users u ON u.uuid=st.uuid
                WHERE s.submission_id=%s AND COALESCE(s.is_deleted,FALSE)=FALSE
                AND COALESCE(st.is_deleted,FALSE)=FALSE AND u.is_deleted=FALSE AND u.role=0
                AND (st.retention_until IS NULL OR st.retention_until >= %s) FOR SHARE""",
                (submission_id, datetime.now(KST).date()),
            )
            row = await cur.fetchone()
        if not row or not row["file_path"]:
            raise AppException(ErrorCode.NOT_FOUND, "다운로드할 증빙 파일이 없습니다.")
        path = row["file_path"].strip().replace("\\", "/").lstrip("/").removeprefix("uploads/")
        validate_file_path_under_root(path)
        await record_audit_log(
            conn, actor=actor, action_type="SUBMISSION_DOWNLOAD_TICKET", target_type="submissions",
            target_id=submission_id, ip_address=get_client_ip(request),
            details={"submission_id": submission_id}, raise_on_error=True,
        )
        await conn.commit()
    except BaseException:
        await rollback_or_close(conn)
        raise
    finally:
        await restore_autocommit_or_close(conn)
    # Issue after the audit commits; no bearer ticket is returned when the audit fails.
    ticket = await create_download_ticket(
        redis, actor.uuid, actor.role, path, ttl_seconds=60,
        actor_id=actor.id, jti=actor.jti, iat=actor.iat,
    )
    return UploadTicketResponse(ticket=ticket, download_url=f"/api/v2/uploads/{quote(path, safe='/')}?ticket={ticket}",
                                expires_in=60)
