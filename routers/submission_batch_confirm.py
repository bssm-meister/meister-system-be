from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from asyncmy.cursors import DictCursor
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, model_validator

from core.audit import record_audit_log
from core.authorization import Actor, require_delegated_permission
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis, restore_autocommit_or_close, rollback_or_close
from core.exceptions import AppException, ErrorCode
from core.security import check_rate_limit, get_client_ip
from schemas.common import SrFormat, StrictBaseModel

router = APIRouter(tags=["Part B - Submissions"])
require_batch_confirm = require_delegated_permission("BATCH_CONFIRM")


class ConfirmationEntry(StrictBaseModel):
    submission_id: int = Field(ge=1, le=2147483647)
    score: Decimal = Field(ge=0, le=999.99, max_digits=5, decimal_places=2)
    version: int = Field(ge=1)


class BatchConfirm(StrictBaseModel):
    entries: list[ConfirmationEntry] = Field(min_length=1, max_length=500)
    comment: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def unique_ids(self):
        if len({entry.submission_id for entry in self.entries}) != len(self.entries):
            raise ValueError("제출 ID가 중복되었습니다.")
        return self


class BatchConfirmResult(BaseModel):
    confirmed_count: int
    stage: str = "TEACHER_CONFIRMED"


@router.post("/submissions/batch-confirm")
async def batch_confirm(
    body: BatchConfirm,
    request: Request,
    actor: Actor = Depends(require_batch_confirm),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[BatchConfirmResult]:
    await check_rate_limit(redis, f"rl:batch-confirm:{actor.uuid}", limit=10, window_seconds=60)
    today = (datetime.now(UTC) + timedelta(hours=9)).date()
    await conn.autocommit(False)
    try:
        async with conn.cursor(cursor=DictCursor) as cur:
            for entry in sorted(body.entries, key=lambda entry: entry.submission_id):
                await cur.execute(
                    """SELECT s.student_id,s.status_code,s.granted_score,s.version,s.approval_stage,
                    s.data_source,s.activity_date,COALESCE(s.activity_grade,r.grade) AS grade,
                    COALESCE(s.activity_year_id,a.year_id) AS year_id,y.status AS year_status,
                    COALESCE(i.max_score,a.max_score) AS max_score
                    FROM submissions s JOIN evaluation_items i ON i.item_id=s.item_id
                    JOIN certification_areas a ON a.area_id=i.area_id
                    JOIN academic_years y ON y.year_id=COALESCE(s.activity_year_id,a.year_id)
                    JOIN students st ON st.student_id=s.student_id
                    JOIN users u ON u.uuid=st.uuid
                    LEFT JOIN student_academic_records r
                    ON r.student_id=s.student_id AND r.year_id=y.year_id
                    WHERE s.submission_id=%s AND COALESCE(s.is_deleted,FALSE)=FALSE
                    AND COALESCE(st.is_deleted,FALSE)=FALSE AND u.is_deleted=FALSE AND u.role=0
                    AND (st.retention_until IS NULL OR st.retention_until >= %s) FOR UPDATE""",
                    (entry.submission_id, today),
                )
                row = await cur.fetchone()
                if not row:
                    raise AppException(ErrorCode.SUBMISSION_NOT_FOUND)
                if row["year_status"] == "CLOSED":
                    raise AppException(ErrorCode.INACTIVE_YEAR)
                if (row["status_code"] not in (1, 2) or row["approval_stage"] != "SUBMITTED"
                        or row["data_source"] != "STUDENT_SUBMISSION" or row["version"] != entry.version):
                    raise AppException(ErrorCode.CONFLICT, "제출 상태 또는 버전을 확인하세요.")
                if row["max_score"] is None or entry.score > row["max_score"]:
                    raise AppException(ErrorCode.INVALID_SCORE)
                if row["grade"] is None or (row["grade"] == 3 and row["activity_date"] is None):
                    raise AppException(ErrorCode.CONFLICT, "활동 학년과 평가월을 확인하세요.")
                if row["grade"] == 3 and 3 <= row["activity_date"].month <= 7:
                    await cur.execute(
                        "SELECT is_closed FROM monthly_evaluation_closures WHERE year_id=%s AND grade=3 AND eval_month=%s FOR SHARE",
                        (row["year_id"], row["activity_date"].month),
                    )
                    closure = await cur.fetchone()
                    if closure and closure["is_closed"]:
                        raise AppException(ErrorCode.EVALUATION_PERIOD_CLOSED)
                await cur.execute(
                    """UPDATE submissions SET status_code=3,approval_stage='TEACHER_CONFIRMED',
                    granted_score=%s,teacher_comment=%s,reviewer_id=%s,reviewed_at=UTC_TIMESTAMP(),version=version+1
                    WHERE submission_id=%s AND version=%s""",
                    (entry.score, body.comment, actor.teachers_id, entry.submission_id, entry.version),
                )
                if cur.rowcount != 1:
                    raise AppException(ErrorCode.CONFLICT)
                await cur.execute(
                    """INSERT INTO submissions_logs(submission_id,modifier_uuid,action_type,old_status_code,
                    new_status_code,old_score,new_score,comment) VALUES (%s,%s,'APPROVE',%s,3,%s,%s,%s)""",
                    (entry.submission_id, actor.uuid, row["status_code"], row["granted_score"], entry.score, body.comment),
                )
                await record_audit_log(
                    conn, actor=actor, action_type="SUBMISSION_APPROVE", target_type="submissions",
                    target_id=entry.submission_id, ip_address=get_client_ip(request),
                    details={"student_id": row["student_id"], "score": str(entry.score)}, raise_on_error=True,
                )
        await conn.commit()
    except BaseException:
        await rollback_or_close(conn)
        raise
    finally:
        await restore_autocommit_or_close(conn)
    return SrFormat.ok(data=BatchConfirmResult(confirmed_count=len(body.entries)),
                       message="2단계 확인평가가 일괄 확정되었습니다.")
