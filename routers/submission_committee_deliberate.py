from datetime import datetime
from typing import Any, Literal

from asyncmy.cursors import DictCursor
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, model_validator

from core.audit import record_audit_log
from core.authorization import Actor, require_delegated_permission
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis, restore_autocommit_or_close, rollback_or_close
from core.exceptions import AppException, ErrorCode
from core.security import check_rate_limit, get_client_ip
from schemas.common import KST, SrFormat, StrictBaseModel

router = APIRouter(tags=["Part B - Submissions"])
require_committee = require_delegated_permission("COMMITTEE_DELIBERATE")


class CommitteeRequest(StrictBaseModel):
    submission_ids: list[int] = Field(min_length=1, max_length=500)
    resolution: Literal["PASSED", "REJECTED"]
    meeting_minutes: str | None = Field(default=None, max_length=10000)

    @model_validator(mode="after")
    def validate_ids(self):
        if any(value < 1 or value > 2147483647 for value in self.submission_ids):
            raise ValueError("유효한 제출 ID가 필요합니다.")
        if len(set(self.submission_ids)) != len(self.submission_ids):
            raise ValueError("제출 ID가 중복되었습니다.")
        return self


class CommitteeResult(BaseModel):
    deliberated_count: int
    resolution: Literal["PASSED", "REJECTED"]
    stage: Literal["COMMITTEE_APPROVED", "REJECTED"]


@router.post("/submissions/committee-deliberate")
async def committee_deliberate(
    body: CommitteeRequest,
    request: Request,
    actor: Actor = Depends(require_committee),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[CommitteeResult]:
    await check_rate_limit(redis, f"rl:committee-deliberate:{actor.uuid}", limit=10, window_seconds=60)
    today = datetime.now(KST).date()
    passed = body.resolution == "PASSED"
    status_code = 7 if passed else 4
    stage = "COMMITTEE_APPROVED" if passed else "REJECTED"
    await conn.autocommit(False)
    try:
        async with conn.cursor(cursor=DictCursor) as cur:
            # Lock all academic years first, in ID order, before locking submissions.
            year_ids = set()
            observed = {}
            for submission_id in sorted(body.submission_ids):
                await cur.execute(
                    """SELECT COALESCE(s.activity_year_id,a.year_id) AS year_id,s.version
                    FROM submissions s JOIN evaluation_items i ON i.item_id=s.item_id
                    JOIN certification_areas a ON a.area_id=i.area_id
                    WHERE s.submission_id=%s AND COALESCE(s.is_deleted,FALSE)=FALSE""",
                    (submission_id,),
                )
                reference = await cur.fetchone()
                if not reference:
                    raise AppException(ErrorCode.SUBMISSION_NOT_FOUND)
                year_ids.add(reference["year_id"])
                observed[submission_id] = (reference["year_id"], reference["version"])
            for year_id in sorted(year_ids):
                await cur.execute("SELECT status FROM academic_years WHERE year_id=%s FOR SHARE", (year_id,))
                year = await cur.fetchone()
                if not year or year["status"] == "CLOSED":
                    raise AppException(ErrorCode.INACTIVE_YEAR)
            for submission_id in sorted(body.submission_ids):
                await cur.execute(
                    """SELECT s.student_id,s.status_code,s.approval_stage,s.version,s.granted_score,
                    s.activity_date,COALESCE(s.activity_grade,r.grade) AS grade,
                    COALESCE(s.activity_year_id,a.year_id) AS year_id,y.status AS year_status
                    FROM submissions s JOIN evaluation_items i ON i.item_id=s.item_id
                    JOIN certification_areas a ON a.area_id=i.area_id
                    JOIN academic_years y ON y.year_id=COALESCE(s.activity_year_id,a.year_id)
                    JOIN students st ON st.student_id=s.student_id JOIN users u ON u.uuid=st.uuid
                    LEFT JOIN student_academic_records r ON r.student_id=s.student_id AND r.year_id=y.year_id
                    WHERE s.submission_id=%s AND COALESCE(s.is_deleted,FALSE)=FALSE
                    AND COALESCE(st.is_deleted,FALSE)=FALSE AND u.is_deleted=FALSE AND u.role=0
                    AND (st.retention_until IS NULL OR st.retention_until >= %s) FOR UPDATE""",
                    (submission_id, today),
                )
                row = await cur.fetchone()
                if not row:
                    raise AppException(ErrorCode.SUBMISSION_NOT_FOUND)
                if row["year_id"] != observed[submission_id][0]:
                    raise AppException(ErrorCode.CONFLICT, "활동 학년도가 변경되었습니다.")
                if row["version"] != observed[submission_id][1]:
                    raise AppException(ErrorCode.CONFLICT, "심의 중 제출 내용이 변경되었습니다. 다시 확인하세요.")
                if row["year_status"] == "CLOSED":
                    raise AppException(ErrorCode.INACTIVE_YEAR)
                if row["status_code"] != 3 or row["approval_stage"] != "TEACHER_CONFIRMED":
                    raise AppException(ErrorCode.VALIDATION_ERROR, "확인 평가가 완료된 실적만 심의할 수 있습니다.")
                if row["grade"] is None or (row["grade"] == 3 and row["activity_date"] is None):
                    raise AppException(ErrorCode.CONFLICT, "활동 학년과 평가월을 확인하세요.")
                if not passed and row["grade"] == 3 and 3 <= row["activity_date"].month <= 7:
                    await cur.execute(
                        "SELECT is_closed FROM monthly_evaluation_closures WHERE year_id=%s AND grade=3 AND eval_month=%s FOR SHARE",
                        (row["year_id"], row["activity_date"].month),
                    )
                    closure = await cur.fetchone()
                    if closure and closure["is_closed"]:
                        raise AppException(ErrorCode.EVALUATION_PERIOD_CLOSED)
                score = row["granted_score"] if passed else 0
                await cur.execute(
                    """UPDATE submissions SET status_code=%s,approval_stage=%s,granted_score=%s,version=version+1
                    WHERE submission_id=%s AND version=%s AND status_code=3 AND approval_stage='TEACHER_CONFIRMED'
                    AND COALESCE(is_deleted,FALSE)=FALSE""",
                    (status_code, stage, score, submission_id, row["version"]),
                )
                if cur.rowcount != 1:
                    raise AppException(ErrorCode.CONFLICT)
                await cur.execute(
                    """INSERT INTO submissions_logs(submission_id,modifier_uuid,action_type,old_status_code,
                    new_status_code,old_score,new_score,comment) VALUES (%s,%s,'COMMITTEE',3,%s,%s,%s,%s)""",
                    (submission_id, actor.uuid, status_code, row["granted_score"], score, body.meeting_minutes),
                )
                await record_audit_log(
                    conn, actor=actor, action_type="COMMITTEE_DELIBERATE", target_type="submissions",
                    target_id=submission_id, ip_address=get_client_ip(request),
                    details={"student_id": row["student_id"], "resolution": body.resolution,
                             "previous_score": str(row["granted_score"]), "score": str(score)}, raise_on_error=True,
                )
        await conn.commit()
    except BaseException:
        await rollback_or_close(conn)
        raise
    finally:
        await restore_autocommit_or_close(conn)
    return SrFormat.ok(data=CommitteeResult(deliberated_count=len(body.submission_ids),
                                           resolution=body.resolution, stage=stage),
                       message="인증위원회 심의가 성공적으로 확정되었습니다.")
