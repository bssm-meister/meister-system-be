import json

from asyncmy.cursors import DictCursor

from core.exceptions import AppException, ErrorCode
from schemas.temporary_criteria import TemporaryItemView
from services.years import transaction


async def create_temporary_item(conn, actor, body, ip_address):
    if actor.role != "teacher" or actor.teachers_id is None:
        raise AppException(ErrorCode.FORBIDDEN)
    # Resolve the year first, then follow the year -> area lock order used by criteria copy.
    async with conn.cursor(cursor=DictCursor) as cur:
        await cur.execute(
            """SELECT y.year FROM certification_areas a
            JOIN academic_years y ON y.year_id=a.year_id WHERE a.area_id=%s""", (body.area_id,),
        )
        year = await cur.fetchone()
    if not year:
        raise AppException(ErrorCode.NOT_FOUND)
    details = {"year": year["year"], "area_id": body.area_id, "name": body.name, "max_score": str(body.max_score)}
    async with transaction(
        conn, actor, "CREATE_TEMPORARY_ITEM", year["year"], ip_address, details,
        audit_target=lambda payload: ("evaluation_items", payload["item_id"]),
    ) as cur:
        await cur.execute("SELECT year_id,status FROM academic_years WHERE year=%s FOR SHARE", (year["year"],))
        locked = await cur.fetchone()
        if locked is None:
            raise AppException(ErrorCode.NOT_FOUND)
        if locked["status"] != "ACTIVE":
            raise AppException(ErrorCode.INACTIVE_YEAR, "활성 학년도에서만 임시 항목을 만들 수 있습니다.")
        await cur.execute(
            "SELECT area_id,grade,max_score FROM certification_areas WHERE area_id=%s AND year_id=%s FOR SHARE",
            (body.area_id, locked["year_id"]),
        )
        area = await cur.fetchone()
        if not area:
            raise AppException(ErrorCode.NOT_FOUND)
        if body.max_score > area["max_score"] or area["grade"] not in (0, body.target_grade):
            raise AppException(ErrorCode.VALIDATION_ERROR, "영역 배점 또는 대상 학년을 확인하세요.")
        await cur.execute(
            """INSERT INTO evaluation_items
            (area_id,name,target_grade,max_score,scoring_type,requires_evidence,rule_config,
            is_temporary,created_by_teacher_id,is_consumed,is_active)
            VALUES (%s,%s,%s,%s,1,FALSE,%s,TRUE,%s,FALSE,TRUE)""",
            (body.area_id, body.name, body.target_grade, body.max_score,
             json.dumps({"type": "FIXED", "score": str(body.max_score)}), actor.teachers_id),
        )
        item_id = cur.lastrowid
        details["item_id"] = item_id
    return TemporaryItemView(
        item_id=item_id, area_id=body.area_id, name=body.name, max_score=float(body.max_score),
        is_temporary=True, is_consumed=False, created_by_teacher_id=actor.teachers_id,
    )
