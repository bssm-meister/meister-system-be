import json

from asyncmy.cursors import DictCursor

from core.audit import record_audit_log
from core.database import restore_autocommit_or_close, rollback_or_close
from core.exceptions import AppException, ErrorCode
from schemas.criteria_item_creation import validate_rule_config
from schemas.criteria_item_update import CriteriaItemUpdated
from services.calculator import (
    SCORING_TYPE_FIXED,
    SCORING_TYPE_HOURLY_ACCUMULATED,
    SCORING_TYPE_LOOKUP_TABLE,
    SCORING_TYPE_NAMES,
    is_designated_hourly_item,
)


async def update_criteria_item(conn, actor, item_id, body, ip_address):
    async with conn.cursor(cursor=DictCursor) as cur:
        await cur.execute(
            """SELECT a.year_id,i.area_id FROM evaluation_items i
            JOIN certification_areas a ON a.area_id=i.area_id WHERE i.item_id=%s""",
            (item_id,),
        )
        reference = await cur.fetchone()
    if reference is None:
        raise AppException(ErrorCode.NOT_FOUND)

    await conn.autocommit(False)
    try:
        async with conn.cursor(cursor=DictCursor) as cur:
            await cur.execute("SELECT status FROM academic_years WHERE year_id=%s FOR UPDATE", (reference["year_id"],))
            year = await cur.fetchone()
            if not year or year["status"] == "CLOSED":
                raise AppException(ErrorCode.INACTIVE_YEAR)
            await cur.execute(
                "SELECT area_id,max_score,name AS area_name,grade FROM certification_areas WHERE area_id=%s AND year_id=%s FOR UPDATE",
                (reference["area_id"], reference["year_id"]),
            )
            area = await cur.fetchone()
            await cur.execute(
                """SELECT item_id,area_id,name,max_score,scoring_type,rule_config,is_active,is_temporary
                FROM evaluation_items WHERE item_id=%s AND area_id=%s FOR UPDATE""",
                (item_id, reference["area_id"]),
            )
            previous = await cur.fetchone()
            if not area or not previous or previous["is_temporary"]:
                raise AppException(ErrorCode.NOT_FOUND)
            effective_area = area
            if body.area_id is not None and body.area_id != reference["area_id"]:
                await cur.execute(
                    "SELECT area_id,max_score,name AS area_name,grade FROM certification_areas WHERE area_id=%s AND year_id=%s FOR UPDATE",
                    (body.area_id, reference["year_id"]),
                )
                target_area = await cur.fetchone()
                if not target_area:
                    raise AppException(ErrorCode.NOT_FOUND, "대상 인증 영역을 찾을 수 없습니다.")
                if (
                    area.get("grade") not in (None, 0)
                    and target_area.get("grade") not in (None, 0)
                    and int(area["grade"]) != int(target_area["grade"])
                ):
                    raise AppException(ErrorCode.VALIDATION_ERROR, "같은 학년의 인증 영역으로만 이동할 수 있습니다.")
                effective_area = target_area
            try:
                config = previous["rule_config"]
                if isinstance(config, str):
                    config = json.loads(config)
                updated = {**previous, "rule_config": config, **body.model_dump(exclude_unset=True)}
                if updated["rule_config"] is not None:
                    if not isinstance(updated["rule_config"], dict):
                        raise ValueError("배점 규칙은 JSON 객체여야 합니다.")
                    validate_rule_config(updated["rule_config"], updated["scoring_type"])
            except (ValueError, KeyError) as exc:
                raise AppException(ErrorCode.VALIDATION_ERROR, "평가 항목의 배점 규칙을 확인하세요.") from exc
            if updated["max_score"] is not None and updated["max_score"] > effective_area["max_score"]:
                raise AppException(ErrorCode.VALIDATION_ERROR, "영역 배점 상한을 초과했습니다.")
            if body.scoring_type is not None and int(updated["scoring_type"]) != int(previous["scoring_type"]):
                new_type = int(updated["scoring_type"])
                if new_type not in (SCORING_TYPE_FIXED, SCORING_TYPE_LOOKUP_TABLE, SCORING_TYPE_HOURLY_ACCUMULATED) or (
                    new_type == SCORING_TYPE_HOURLY_ACCUMULATED
                    and not is_designated_hourly_item(effective_area.get("area_name"), updated["name"])
                ):
                    raise AppException(
                        ErrorCode.VALIDATION_ERROR,
                        "일반 세부 항목은 고정점수형 또는 구간/등급표 환산만 사용할 수 있습니다. 시간비례 누적은 봉사시간 항목에만 사용할 수 있습니다.",
                    )
            if (body.name is not None or body.scoring_type is not None or body.area_id is not None) and (
                int(updated["scoring_type"]) == SCORING_TYPE_HOURLY_ACCUMULATED
                and not is_designated_hourly_item(effective_area.get("area_name"), updated["name"])
            ):
                raise AppException(
                    ErrorCode.VALIDATION_ERROR,
                    "일반 세부 항목은 고정점수형 또는 구간/등급표 환산만 사용할 수 있습니다. 시간비례 누적은 봉사시간 항목에만 사용할 수 있습니다.",
                )
            if any(updated[key] != (config if key == "rule_config" else previous[key])
                   for key in ("name", "max_score", "scoring_type", "rule_config")):
                await cur.execute(
                    """SELECT submission_id FROM submissions WHERE item_id=%s
                    AND status_code IN (3,7,8) AND COALESCE(is_deleted,FALSE)=FALSE LIMIT 1 FOR UPDATE""",
                    (item_id,),
                )
                if await cur.fetchone():
                    raise AppException(ErrorCode.CONFLICT, "인정된 실적이 연결된 항목의 이름과 배점 규칙은 변경할 수 없습니다.")
            area_changed = body.area_id is not None and body.area_id != reference["area_id"]
            config_json = json.dumps(updated["rule_config"], ensure_ascii=False) if updated["rule_config"] is not None else None
            await cur.execute(
                """UPDATE evaluation_items
                SET area_id=%s,group_id=CASE WHEN %s THEN NULL ELSE group_id END,
                    name=%s,max_score=%s,scoring_type=%s,rule_config=%s,is_active=%s
                WHERE item_id=%s""",
                (updated["area_id"], area_changed, updated["name"], updated["max_score"], updated["scoring_type"], config_json,
                 bool(updated["is_active"]), item_id),
            )
            result = CriteriaItemUpdated(
                item_id=item_id, area_id=updated["area_id"], name=updated["name"], max_score=updated["max_score"],
                scoring_type=SCORING_TYPE_NAMES[updated["scoring_type"]], rule_config=updated["rule_config"],
                is_active=bool(updated["is_active"]),
            )
        await record_audit_log(
            conn, actor=actor, action_type="UPDATE_CRITERIA_ITEM", target_type="evaluation_items",
            target_id=item_id, ip_address=ip_address, details={"previous": previous,
            "updated": result.model_dump(mode="json")}, raise_on_error=True,
        )
        await conn.commit()
        return result
    except BaseException:
        await rollback_or_close(conn)
        raise
    finally:
        await restore_autocommit_or_close(conn)
