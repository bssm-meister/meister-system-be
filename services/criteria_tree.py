import json

from asyncmy.cursors import DictCursor

from core.exceptions import AppException, ErrorCode
from schemas.criteria_tree import CriteriaTreeArea, CriteriaTreeItem


async def load_criteria_tree(conn, year, grade, *, include_inactive=False):
    async with conn.cursor(cursor=DictCursor) as cur:
        await cur.execute(
            """SELECT a.area_id,a.name AS area_name,a.ratio_pct AS ratio,a.max_score AS area_max_score,
            i.item_id,i.name AS item_name,i.max_score AS item_max_score,i.target_grade,i.scoring_type,
            i.requires_evidence,i.is_active,i.rule_config
            FROM academic_years y JOIN certification_areas a ON a.year_id=y.year_id
            LEFT JOIN evaluation_items i ON i.area_id=a.area_id AND (%s OR COALESCE(i.is_active,FALSE)=TRUE)
                AND COALESCE(i.is_temporary,FALSE)=FALSE
                AND (%s IS NULL OR COALESCE(i.target_grade,0) IN (0,%s))
            WHERE ((%s IS NULL AND y.status='ACTIVE') OR y.year=%s)
                AND a.grade=CASE WHEN EXISTS (
                    SELECT 1 FROM certification_areas grade_area
                    WHERE grade_area.year_id=a.year_id AND grade_area.grade=COALESCE(%s,0)
                ) THEN COALESCE(%s,0) ELSE CASE WHEN %s IS NULL THEN a.grade ELSE 0 END END
            ORDER BY a.display_order,a.area_id,i.display_order,i.item_id""",
            (include_inactive, grade, grade, year, year, grade, grade, grade),
        )
        rows = await cur.fetchall()
    areas = {}
    for row in rows:
        area_id = row["area_id"]
        if area_id not in areas:
            areas[area_id] = CriteriaTreeArea(area_id=area_id, area_name=row["area_name"],
                                            ratio=row["ratio"], max_score=row["area_max_score"])
        if row["item_id"] is not None:
            config = row["rule_config"]
            if isinstance(config, str):
                try:
                    config = json.loads(config)
                except json.JSONDecodeError as exc:
                    raise AppException(ErrorCode.CONFLICT, "항목 배점 규칙을 확인해야 합니다.") from exc
            if config is not None and not isinstance(config, dict):
                raise AppException(ErrorCode.CONFLICT, "항목 배점 규칙은 JSON 객체여야 합니다.")
            areas[area_id].items.append(CriteriaTreeItem(
                item_id=row["item_id"], name=row["item_name"], max_score=row["item_max_score"],
                target_grade=row["target_grade"], scoring_type=row["scoring_type"],
                requires_evidence=bool(row["requires_evidence"]),
                is_active=bool(row.get("is_active", True)),
                rule_config=config,
            ))
    return list(areas.values())
