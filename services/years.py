from contextlib import asynccontextmanager
from datetime import UTC

from asyncmy.cursors import DictCursor
from asyncmy.errors import IntegrityError

from core.audit import record_audit_log
from core.exceptions import AppException, ErrorCode
from schemas.common import KST, now_kst_iso
from schemas.years import YearView
from services.criteria_seed import OFFICIAL, seed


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


async def years(conn):
    async with conn.cursor(cursor=DictCursor) as cur:
        await cur.execute("SELECT year,status,is_activated,created_at FROM academic_years ORDER BY year DESC")
        rows = await cur.fetchall()
        return [
            YearView(
                year=r["year"],
                status=r["status"],
                is_activated=bool(r["is_activated"]),
                created_at=r["created_at"].replace(tzinfo=UTC).astimezone(KST) if r["created_at"] else None,
            )
            for r in rows
        ]


async def lock_year(cur, year):
    await cur.execute("SELECT year_id,status,is_activated FROM academic_years WHERE year=%s FOR UPDATE", (year,))
    row = await cur.fetchone()
    if not row:
        raise AppException(ErrorCode.NOT_FOUND)
    if row["status"] == "CLOSED":
        raise AppException(ErrorCode.INACTIVE_YEAR)
    return row


async def ensure_ready(cur, year_id):
    await cur.execute("SELECT area_id,name,max_score FROM certification_areas WHERE year_id=%s FOR UPDATE", (year_id,))
    areas = await cur.fetchall()
    expected = {name: score for name, _, score in OFFICIAL}
    if len(areas) != 5 or {a["name"]: a["max_score"] for a in areas} != expected:
        raise AppException(ErrorCode.CONFLICT, "공식 5영역 설정을 완료한 뒤 활성화해야 합니다.")
    await cur.execute("SELECT policy_id FROM certification_policies WHERE year_id=%s FOR UPDATE", (year_id,))
    if not await cur.fetchone():
        raise AppException(ErrorCode.CONFLICT, "인증 정책이 없습니다.")
    await cur.execute(
        "SELECT area_id,grade,s_threshold_pct,a_threshold_pct,b_threshold_pct FROM area_grade_thresholds WHERE year_id=%s FOR UPDATE",
        (year_id,),
    )
    rules = await cur.fetchall()
    keys = {(r["area_id"], r["grade"]) for r in rules
            if 0 <= r["b_threshold_pct"] < r["a_threshold_pct"] < r["s_threshold_pct"] <= 100}
    if not {(a["area_id"], g) for a in areas for g in range(4)} <= keys:
        raise AppException(ErrorCode.CONFLICT, "공통 및 학년별 급간 설정이 필요합니다.")


async def create_year(conn, actor, body, ip_address):
    async with transaction(
        conn, actor, "CREATE_YEAR", body.year, ip_address, {"year": body.year, "status": body.status}
    ) as cur:
        await cur.execute(
            """INSERT INTO academic_years(year,status,is_activated,archived_at)
            VALUES (%s,%s,%s,IF(%s='CLOSED',UTC_TIMESTAMP(),NULL))""",
            (body.year, body.status, body.status == "ACTIVE", body.status),
        )
        year_id = cur.lastrowid
        if body.year == 2026 and body.status != "CLOSED":
            await seed(cur, year_id)
        if body.status == "ACTIVE":
            await ensure_ready(cur, year_id)
    return body


async def change_year(conn, actor, year, body, ip_address):
    active = body.status == "ACTIVE"
    details = {"year": year, "status": body.status, "is_activated": active}
    async with transaction(conn, actor, "CHANGE_YEAR", year, ip_address, details) as cur:
        previous = await lock_year(cur, year)
        year_id = previous["year_id"]
        if active:
            await ensure_ready(cur, year_id)
        previous_active = previous["is_activated"]
        details["previous"] = {
            "status": previous["status"],
            "is_activated": None if previous_active is None else bool(previous_active),
        }
        await cur.execute(
            """UPDATE academic_years SET status=%s,is_activated=%s,
            archived_at=IF(%s='CLOSED',UTC_TIMESTAMP(),NULL) WHERE year_id=%s""",
            (body.status, active, body.status, year_id),
        )
    return {"year": year, "status": body.status, "is_activated": active, "updated_at": now_kst_iso()}
