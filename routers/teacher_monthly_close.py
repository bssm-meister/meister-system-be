from typing import Any, Literal

from asyncmy.cursors import DictCursor
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from core.audit import record_audit_log
from core.authorization import Actor, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis, restore_autocommit_or_close, rollback_or_close
from core.exceptions import AppException, ErrorCode
from core.security import check_rate_limit, get_client_ip
from schemas.common import SrFormat, StrictBaseModel

router = APIRouter(tags=["Part B - Teachers"])


class MonthlyCloseRequest(StrictBaseModel):
    year: int = Field(ge=1000, le=9998)
    month: int = Field(ge=3, le=7)
    comment: str | None = Field(default=None, max_length=2000)


class MonthlyCloseResult(BaseModel):
    year: int
    month: int
    is_closed: Literal[True] = True


@router.post("/teachers/evaluations/monthly/close")
async def close_monthly_evaluation(
    body: MonthlyCloseRequest,
    request: Request,
    actor: Actor = Depends(require_roles("admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[MonthlyCloseResult]:
    await check_rate_limit(redis, f"rl:monthly-evaluation-close:{actor.uuid}", limit=10, window_seconds=60)
    await conn.autocommit(False)
    try:
        async with conn.cursor(cursor=DictCursor) as cur:
            # Writers lock the academic year for sharing before checking the month.
            await cur.execute("SELECT year_id,status FROM academic_years WHERE year=%s FOR UPDATE", (body.year,))
            year = await cur.fetchone()
            if not year:
                raise AppException(ErrorCode.NOT_FOUND)
            if year["status"] == "CLOSED":
                raise AppException(ErrorCode.INACTIVE_YEAR)
            await cur.execute(
                """SELECT closure_id,is_closed FROM monthly_evaluation_closures
                WHERE year_id=%s AND grade=3 AND eval_month=%s FOR UPDATE""",
                (year["year_id"], body.month),
            )
            closure = await cur.fetchone()
            if closure and closure["is_closed"]:
                raise AppException(ErrorCode.EVALUATION_PERIOD_CLOSED)
            if closure:
                await cur.execute(
                    """UPDATE monthly_evaluation_closures SET is_closed=TRUE,closed_by_uuid=%s,comment=%s,
                    closed_at=UTC_TIMESTAMP() WHERE closure_id=%s""",
                    (actor.uuid, body.comment, closure["closure_id"]),
                )
            else:
                await cur.execute(
                    """INSERT INTO monthly_evaluation_closures(year_id,grade,eval_month,is_closed,closed_by_uuid,comment)
                    VALUES (%s,3,%s,TRUE,%s,%s)""",
                    (year["year_id"], body.month, actor.uuid, body.comment),
                )
            await record_audit_log(
                conn, actor=actor, action_type="MONTHLY_EVALUATION_CLOSE", target_type="academic_years",
                target_id=year["year_id"], ip_address=get_client_ip(request),
                details={"year": body.year, "month": body.month, "comment": body.comment}, raise_on_error=True,
            )
        await conn.commit()
    except BaseException:
        await rollback_or_close(conn)
        raise
    finally:
        await restore_autocommit_or_close(conn)
    return SrFormat.ok(data=MonthlyCloseResult(year=body.year, month=body.month),
                       message="해당 월별 평가 차수가 마감 확정되었습니다.")
