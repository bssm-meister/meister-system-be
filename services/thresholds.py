from contextlib import asynccontextmanager
from decimal import ROUND_DOWN, Decimal

from asyncmy.cursors import DictCursor
from asyncmy.errors import IntegrityError

from core.audit import record_audit_log
from core.exceptions import AppException, ErrorCode
from schemas.common import now_kst_iso
from schemas.thresholds import Threshold
from services.calculator import calculate_student_certification, to_decimal


@asynccontextmanager
async def transaction(conn, actor, action, year, ip_address, details):
    await conn.autocommit(False)
    try:
        async with conn.cursor(cursor=DictCursor) as cur:
            yield cur
        await record_audit_log(
            conn,
            actor=actor,
            action_type=action,
            target_type="academic_years",
            target_id=year,
            ip_address=ip_address,
            details=details,
            raise_on_error=True,
        )
        await conn.commit()
    except BaseException as exc:
        try:
            await conn.rollback()
        except Exception:  # noqa: BLE001
            conn.close()
        if isinstance(exc, IntegrityError) and exc.args[0] == 1062:
            raise AppException(ErrorCode.CONFLICT, "학년도 또는 활성 연도가 중복됩니다.") from exc
        raise
    finally:
        try:
            await conn.autocommit(True)
        except Exception:  # noqa: BLE001
            conn.close()


async def lock_year(cur, year, *, forbid_active=False):
    await cur.execute("SELECT year_id,status FROM academic_years WHERE year=%s FOR UPDATE", (year,))
    row = await cur.fetchone()
    if not row:
        raise AppException(ErrorCode.NOT_FOUND)
    if row["status"] == "CLOSED":
        raise AppException(ErrorCode.INACTIVE_YEAR)
    if forbid_active and row["status"] == "ACTIVE":
        raise AppException(ErrorCode.CONFLICT, "활성 학년도에는 인증 급간을 삭제할 수 없습니다.")
    return row["year_id"]


async def load_thresholds(conn, year, grade):
    async with conn.cursor(cursor=DictCursor) as cur:
        await cur.execute(
            """SELECT a.area_id,a.name AS area_name,t.grade,t.s_threshold_pct,t.a_threshold_pct,
            t.b_threshold_pct,t.s_min_score,t.a_min_score,t.b_min_score
            FROM academic_years y JOIN certification_areas a ON a.year_id=y.year_id
            JOIN area_grade_thresholds t ON t.year_id=y.year_id AND t.area_id=a.area_id
            WHERE ((%s IS NULL AND y.status='ACTIVE') OR y.year=%s)
            AND ((%s IS NULL AND t.grade BETWEEN 0 AND 3) OR t.grade=%s)
            ORDER BY t.grade,a.display_order,a.area_id""",
            (year, year, grade, grade),
        )
        return await cur.fetchall()


async def threshold_views(conn, year, grade):
    return [Threshold(**{k: r[k] for k in Threshold.model_fields}) for r in await load_thresholds(conn, year, grade)]


async def evaluate_grade(conn, year, grade, areas, submissions, merits, **kwargs):
    if isinstance(grade, bool) or not isinstance(grade, int) or grade not in (1, 2, 3):
        raise AppException(ErrorCode.VALIDATION_ERROR, "학년은 1, 2, 3 중 하나여야 합니다.")
    rules = {r["area_id"]: r for r in await load_thresholds(conn, year, grade)}
    if not areas or any(a["area_id"] not in rules for a in areas):
        raise AppException(ErrorCode.CONFLICT, "학년별 급간 설정이 누락되었습니다.")
    return calculate_student_certification(
        areas, submissions, merits, student_grade=grade, thresholds_by_area=rules, strict_thresholds=True, **kwargs
    )


async def save_thresholds(conn, actor, body, ip_address):
    grouped = body.grouped()
    modes = body.row_modes()
    details = {
        "year": body.year,
        "mode": body.mode,
        "areas": [
            {
                "area_id": area,
                "grade": grade,
                "mode": modes[area, grade],
                **{key: str(value) for key, value in levels.items()},
            }
            for (area, grade), levels in grouped.items()
        ],
    }
    async with transaction(conn, actor, "SET_THRESHOLDS", body.year, ip_address, details) as cur:
        year_id = await lock_year(cur, body.year)
        await cur.execute(
            "SELECT area_id,grade,max_score FROM certification_areas WHERE year_id=%s FOR UPDATE", (year_id,)
        )
        areas = {r["area_id"]: r for r in await cur.fetchall()}
        for index, ((area, grade), levels) in enumerate(grouped.items()):
            area_row = areas.get(area)
            if area_row is None or area_row["grade"] not in (0, grade):
                raise AppException(ErrorCode.VALIDATION_ERROR, "해당 연도·학년의 영역이 아닙니다.")
            await cur.execute(
                """SELECT s_threshold_pct,a_threshold_pct,b_threshold_pct,s_min_score,a_min_score,b_min_score
                FROM area_grade_thresholds WHERE year_id=%s AND grade=%s AND area_id=%s FOR UPDATE""",
                (year_id, grade, area),
            )
            details["areas"][index]["previous"] = await cur.fetchone()
            if modes[area, grade] == "RAW_SCORE":
                max_score = to_decimal(area_row.get("max_score"), "0")
                if max_score <= 0:
                    raise AppException(
                        ErrorCode.VALIDATION_ERROR, "영역 만점이 0 이하이면 원점수 급간을 설정할 수 없습니다."
                    )
                s_raw, a_raw, b_raw = levels["S"], levels["A"], levels["B"]
                if s_raw > max_score:
                    raise AppException(ErrorCode.VALIDATION_ERROR, "원점수 급간은 영역 만점을 초과할 수 없습니다.")
                pct_cuts = tuple(
                    ((raw / max_score) * Decimal(100)).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
                    for raw in (s_raw, a_raw, b_raw)
                )
                raw_cuts = (s_raw, a_raw, b_raw)
                details["areas"][index]["computed_pct"] = dict(zip("SAB", (str(p) for p in pct_cuts)))
                await cur.execute(
                    """INSERT INTO area_grade_thresholds
                    (year_id,grade,area_id,s_threshold_pct,a_threshold_pct,b_threshold_pct,
                     s_min_score,a_min_score,b_min_score)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE
                    s_threshold_pct=%s,a_threshold_pct=%s,b_threshold_pct=%s,
                    s_min_score=%s,a_min_score=%s,b_min_score=%s""",
                    (year_id, grade, area, *pct_cuts, *raw_cuts, *pct_cuts, *raw_cuts),
                )
            else:
                cuts = (levels["S"], levels["A"], levels["B"])
                await cur.execute(
                    """INSERT INTO area_grade_thresholds
                    (year_id,grade,area_id,s_threshold_pct,a_threshold_pct,b_threshold_pct,
                     s_min_score,a_min_score,b_min_score)
                    VALUES (%s,%s,%s,%s,%s,%s,NULL,NULL,NULL) ON DUPLICATE KEY UPDATE
                    s_threshold_pct=%s,a_threshold_pct=%s,b_threshold_pct=%s,
                    s_min_score=NULL,a_min_score=NULL,b_min_score=NULL""",
                    (year_id, grade, area, *cuts, *cuts),
                )
    grades = {g for _, g in grouped}
    return {
        "year": body.year,
        "grade": next(iter(grades)) if len(grades) == 1 else None,
        "saved_count": len(body.thresholds),
        "updated_at": now_kst_iso(),
    }


async def remove_threshold(conn, actor, year, grade, area_id, ip_address):
    details = {"year": year, "grade": grade, "area_id": area_id}
    async with transaction(conn, actor, "DELETE_THRESHOLD", year, ip_address, details) as cur:
        year_id = await lock_year(cur, year, forbid_active=True)
        await cur.execute(
            """SELECT s_threshold_pct,a_threshold_pct,b_threshold_pct,s_min_score,a_min_score,b_min_score
            FROM area_grade_thresholds WHERE year_id=%s AND grade=%s AND area_id=%s FOR UPDATE""",
            (year_id, grade, area_id),
        )
        details["previous"] = await cur.fetchone()
        if not details["previous"]:
            raise AppException(ErrorCode.NOT_FOUND)
        await cur.execute(
            "DELETE FROM area_grade_thresholds WHERE year_id=%s AND grade=%s AND area_id=%s", (year_id, grade, area_id)
        )
        if not cur.rowcount:
            raise AppException(ErrorCode.NOT_FOUND)
    return {"year": year, "grade": grade, "area_id": area_id}
