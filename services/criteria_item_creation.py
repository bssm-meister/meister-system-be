import json

from asyncmy.cursors import DictCursor

from core.audit import record_audit_log
from core.database import restore_autocommit_or_close, rollback_or_close
from core.exceptions import AppException, ErrorCode
from schemas.criteria_item_creation import CreatedCriteriaItem
from services.calculator import (
    SCORING_TYPE_FIXED,
    SCORING_TYPE_HOURLY_ACCUMULATED,
    SCORING_TYPE_LOOKUP_TABLE,
    is_designated_hourly_item,
)


async def create_criteria_item(conn, actor, area_id, body, ip_address):
    async with conn.cursor(cursor=DictCursor) as cur:
        await cur.execute("SELECT year_id FROM certification_areas WHERE area_id=%s", (area_id,))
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
                "SELECT area_id,name,grade,max_score FROM certification_areas WHERE area_id=%s AND year_id=%s FOR UPDATE",
                (area_id, reference["year_id"]),
            )
            area = await cur.fetchone()
            if not area:
                raise AppException(ErrorCode.NOT_FOUND)
            if area["grade"] not in (0, body.target_grade) or body.max_score > area["max_score"]:
                raise AppException(ErrorCode.VALIDATION_ERROR, "영역의 학년과 배점 상한을 확인하세요.")
            if body.scoring_type not in (SCORING_TYPE_FIXED, SCORING_TYPE_LOOKUP_TABLE, SCORING_TYPE_HOURLY_ACCUMULATED) or (
                body.scoring_type == SCORING_TYPE_HOURLY_ACCUMULATED
                and not is_designated_hourly_item(area.get("name"), body.name)
            ):
                raise AppException(
                    ErrorCode.VALIDATION_ERROR,
                    "일반 세부 항목은 고정점수형 또는 구간/등급표 환산만 사용할 수 있습니다. 시간비례 누적은 봉사시간 항목에만 사용할 수 있습니다.",
                )
            await cur.execute(
                """INSERT INTO evaluation_items
                (area_id,name,target_grade,max_score,scoring_type,requires_evidence,rule_config,is_active,is_temporary)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,FALSE)""",
                (area_id, body.name, body.target_grade, body.max_score, body.scoring_type, body.requires_evidence,
                 json.dumps(body.rule_config, ensure_ascii=False) if body.rule_config is not None else None, body.is_active),
            )
            item_id = cur.lastrowid
        await record_audit_log(
            conn, actor=actor, action_type="CREATE_CRITERIA_ITEM", target_type="evaluation_items", target_id=item_id,
            ip_address=ip_address, details={"area_id": area_id, "year_id": reference["year_id"],
                                          "created": body.model_dump(mode="json")}, raise_on_error=True,
        )
        await conn.commit()
        return CreatedCriteriaItem(item_id=item_id, name=body.name)
    except BaseException:
        await rollback_or_close(conn)
        raise
    finally:
        await restore_autocommit_or_close(conn)
