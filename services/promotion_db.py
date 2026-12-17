"""진급 단위의 감사 로그와 데이터 변경을 함께 커밋합니다."""

from contextlib import asynccontextmanager

from asyncmy.cursors import DictCursor
from asyncmy.errors import IntegrityError

from core.audit import record_audit_log
from core.database import safe_close_connection
from core.exceptions import AppException, ErrorCode


@asynccontextmanager
async def transaction(conn, actor, action, target_id, ip_address, details):
    try:
        await conn.autocommit(False)
    except BaseException:
        safe_close_connection(conn)
        raise

    try:
        async with conn.cursor(cursor=DictCursor) as cur:
            yield cur
        await record_audit_log(
            conn,
            actor=actor,
            action_type=action,
            target_type="students" if action == "PROMOTION_REVIEW" else "academic_years",
            target_id=target_id,
            ip_address=ip_address,
            details=details,
            raise_on_error=True,
        )
        await conn.commit()
    except BaseException as exc:
        try:
            await conn.rollback()
            await conn.autocommit(True)
        except BaseException:  # noqa: BLE001 -- 원본 예외와 작업 취소를 보존합니다.
            # 롤백이 실패한 연결에서 autocommit을 켜면 미완료 쓰기가 커밋될 수 있습니다.
            safe_close_connection(conn)
        if isinstance(exc, IntegrityError) and exc.args[:1] == (1062,):
            raise AppException(ErrorCode.CONFLICT, "진급 처리 중 중복된 데이터가 발견되었습니다.") from exc
        raise
    else:
        try:
            await conn.autocommit(True)
        except BaseException:
            safe_close_connection(conn)
            raise
