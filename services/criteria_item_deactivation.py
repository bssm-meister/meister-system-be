from asyncmy.cursors import DictCursor

from core.audit import record_audit_log
from core.database import restore_autocommit_or_close, rollback_or_close
from core.exceptions import AppException, ErrorCode
from schemas.common import now_kst_iso
from schemas.criteria_item_deactivation import DeactivatedCriteriaItem


async def deactivate_criteria_item(conn, actor, item_id, ip_address, *, hard: bool = False):
    async with conn.cursor(cursor=DictCursor) as cur:
        await cur.execute(
            """SELECT a.year_id FROM evaluation_items i
            JOIN certification_areas a ON a.area_id=i.area_id WHERE i.item_id=%s""", (item_id,),
        )
        reference = await cur.fetchone()
    if not reference:
        raise AppException(ErrorCode.NOT_FOUND)
    await conn.autocommit(False)
    try:
        async with conn.cursor(cursor=DictCursor) as cur:
            await cur.execute("SELECT status FROM academic_years WHERE year_id=%s FOR UPDATE", (reference["year_id"],))
            year = await cur.fetchone()
            if not year:
                raise AppException(ErrorCode.NOT_FOUND)
            if year["status"] == "CLOSED":
                raise AppException(ErrorCode.INACTIVE_YEAR)
            await cur.execute(
                """SELECT i.is_active FROM evaluation_items i JOIN certification_areas a ON a.area_id=i.area_id
                WHERE i.item_id=%s AND a.year_id=%s FOR UPDATE""", (item_id, reference["year_id"]),
            )
            previous = await cur.fetchone()
            if previous is None:
                raise AppException(ErrorCode.NOT_FOUND)
            if hard:
                await cur.execute("SELECT 1 FROM submissions WHERE item_id=%s LIMIT 1", (item_id,))
                if await cur.fetchone():
                    raise AppException(
                        ErrorCode.CONFLICT,
                        "제출된 실적이 있는 항목은 삭제할 수 없습니다. 비활성화(사용 안 함)를 유지해 주세요.",
                    )
                await cur.execute("DELETE FROM evaluation_items WHERE item_id=%s", (item_id,))
                action_type = "DELETE_CRITERIA_ITEM"
            else:
                await cur.execute("UPDATE evaluation_items SET is_active=FALSE WHERE item_id=%s", (item_id,))
                action_type = "DEACTIVATE_CRITERIA_ITEM"
            result = DeactivatedCriteriaItem(item_id=item_id, deleted_at=now_kst_iso())
        await record_audit_log(
            conn, actor=actor, action_type=action_type, target_type="evaluation_items",
            target_id=item_id, ip_address=ip_address,
            details={"previous_is_active": previous["is_active"], "is_active": False, "hard_delete": hard,
                     "deleted_at": result.deleted_at.isoformat(), "year_id": reference["year_id"]}, raise_on_error=True,
        )
        await conn.commit()
        return result
    except BaseException:
        await rollback_or_close(conn)
        raise
    finally:
        await restore_autocommit_or_close(conn)
