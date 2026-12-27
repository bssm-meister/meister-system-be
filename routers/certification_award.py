import json
from datetime import date
from typing import Any, Literal

from asyncmy.cursors import DictCursor
from asyncmy.errors import IntegrityError
from fastapi import APIRouter, Depends, Request
from pydantic import AliasChoices, BaseModel, Field, StrictInt, model_validator

from core.audit import record_audit_log
from core.authorization import Actor, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis, restore_autocommit_or_close, rollback_or_close
from core.exceptions import AppException, ErrorCode
from core.security import check_rate_limit, get_client_ip
from schemas.common import SrFormat, StrictBaseModel
from services.student_cumulative_status import cumulative_record, load_cumulative_status

router = APIRouter(tags=["Part B - Submissions"])


class AwardRequest(StrictBaseModel):
    student_ids: list[StrictInt] = Field(min_length=1, max_length=500, validation_alias=AliasChoices("student_ids", "studentIds"))
    award_date: date = Field(validation_alias=AliasChoices("award_date", "awardDate"))
    serial_prefix: str | None = Field(
        default=None, min_length=1, max_length=70, pattern=r"^[A-Za-z0-9_-]+$",
        validation_alias=AliasChoices("serial_prefix", "certificateSerialPrefix"),
    )
    year: int | None = Field(default=None, ge=1000, le=9998)

    @model_validator(mode="after")
    def validate_students(self):
        if any(student_id < 1 or student_id > 2147483647 for student_id in self.student_ids):
            raise ValueError("유효한 학생 ID가 필요합니다.")
        if len(set(self.student_ids)) != len(self.student_ids):
            raise ValueError("학생 ID가 중복되었습니다.")
        return self


class AwardSerial(BaseModel):
    student_id: int
    serial_no: str


class AwardResult(BaseModel):
    awarded_students_count: int
    stage: Literal["AWARDED"] = "AWARDED"
    serial_numbers: list[AwardSerial]


@router.post("/submissions/award")
async def award_certificates(
    body: AwardRequest,
    request: Request,
    actor: Actor = Depends(require_roles("admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[AwardResult]:
    await check_rate_limit(redis, f"rl:certificate-award:{actor.uuid}", limit=10, window_seconds=60)
    serials = []
    await conn.autocommit(False)
    try:
        async with conn.cursor(cursor=DictCursor) as cur:
            # Lock students in a stable order before checking eligibility and assigning serials.
            for student_id in sorted(body.student_ids):
                await cur.execute(
                    """SELECT s.student_id FROM students s JOIN users u ON u.uuid=s.uuid
                    WHERE s.student_id=%s AND COALESCE(s.is_deleted,FALSE)=FALSE AND u.is_deleted=FALSE
                    AND s.enrollment_status IN ('ENROLLED','RETAINED','GRADUATED')
                    AND (s.retention_until IS NULL OR s.retention_until>=CURDATE()) FOR UPDATE""",
                    (student_id,),
                )
                if not await cur.fetchone():
                    raise AppException(ErrorCode.NOT_FOUND, "학생 학적을 확인하세요.")
            for student_id in sorted(body.student_ids):
                await cur.execute("SELECT award_id FROM certification_awards WHERE student_id=%s FOR UPDATE", (student_id,))
                if await cur.fetchone():
                    raise AppException(ErrorCode.CONFLICT, "이미 인증서가 수여된 학생입니다.")
                records = await cumulative_record(conn, student_id)
                if body.year is not None and records[0]["year"] != body.year:
                    raise AppException(ErrorCode.VALIDATION_ERROR, "요청 학년도와 학생 학적이 일치하지 않습니다.")
                if records[0]["grade"] != 3:
                    raise AppException(ErrorCode.VALIDATION_ERROR, "3학년 학생만 수여할 수 있습니다.")
                assessment = await load_cumulative_status(conn, student_id, records, include_yearly_summary=False)
                if not assessment["graduation_cert_eligible"]:
                    raise AppException(ErrorCode.VALIDATION_ERROR, "졸업 인증 적격 기준을 충족하지 못했습니다.")
                year_ids = [record["year_id"] for record in records]
                year_scope = (*year_ids, *((year_ids[-1],) * (3 - len(year_ids))))
                await cur.execute(
                    """SELECT s.submission_id,s.status_code,s.version FROM submissions s
                    JOIN evaluation_items i ON i.item_id=s.item_id JOIN certification_areas a ON a.area_id=i.area_id
                    WHERE s.student_id=%s AND COALESCE(s.activity_year_id,a.year_id) IN (%s,%s,%s)
                    AND COALESCE(s.is_deleted,FALSE)=FALSE AND s.status_code IN (1,2,3,6,7,8)
                    ORDER BY s.submission_id FOR UPDATE""", (student_id, *year_scope),
                )
                submissions = await cur.fetchall()
                if not any(row["status_code"] == 7 for row in submissions) or any(
                    row["status_code"] != 7 for row in submissions
                ):
                    raise AppException(ErrorCode.VALIDATION_ERROR, "모든 미완료 실적의 위원회 심의를 확인하세요.")
                await cur.execute(
                    """INSERT INTO certification_awards(student_id,year_id,award_date,awarded_by_uuid,assessment_json)
                    VALUES (%s,%s,%s,%s,%s)""",
                    (student_id, records[0]["year_id"], body.award_date, actor.uuid,
                     json.dumps(assessment, ensure_ascii=False)),
                )
                award_id = cur.lastrowid
                prefix = body.serial_prefix or f"BSSM-MEISTER-{records[0]['year']}"
                serial = f"{prefix.rstrip('-')}-{award_id:04d}"
                await cur.execute("UPDATE certification_awards SET serial_no=%s WHERE award_id=%s", (serial, award_id))
                for submission in submissions:
                    await cur.execute(
                        """UPDATE submissions SET status_code=8,approval_stage='AWARDED',version=version+1
                        WHERE submission_id=%s AND version=%s AND status_code=7 AND approval_stage='COMMITTEE_APPROVED'""",
                        (submission["submission_id"], submission["version"]),
                    )
                    if cur.rowcount != 1:
                        raise AppException(ErrorCode.CONFLICT, "심의 상태가 변경되었습니다.")
                    await cur.execute(
                        """INSERT INTO submissions_logs(submission_id,modifier_uuid,action_type,old_status_code,
                        new_status_code,old_score,new_score,comment)
                        SELECT submission_id,%s,'AWARD',7,8,granted_score,granted_score,%s
                        FROM submissions WHERE submission_id=%s""", (actor.uuid, serial, submission["submission_id"]),
                    )
                await record_audit_log(
                    conn, actor=actor, action_type="CERTIFICATION_AWARD", target_type="certification_awards",
                    target_id=award_id, ip_address=get_client_ip(request),
                    details={"student_id": student_id, "serial_no": serial, "award_date": body.award_date.isoformat()},
                    raise_on_error=True,
                )
                serials.append(AwardSerial(student_id=student_id, serial_no=serial))
        await conn.commit()
    except IntegrityError as exc:
        await rollback_or_close(conn)
        if exc.args and exc.args[0] == 1062:
            raise AppException(ErrorCode.CONFLICT, "이미 수여됐거나 인증서 번호가 중복됩니다.") from exc
        raise
    except BaseException:
        await rollback_or_close(conn)
        raise
    finally:
        await restore_autocommit_or_close(conn)
    return SrFormat.ok(data=AwardResult(awarded_students_count=len(serials), serial_numbers=serials),
                       message="인증서가 공식 수여 발급되었습니다.")
