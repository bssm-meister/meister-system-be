import inspect
import re
from contextlib import asynccontextmanager
from datetime import UTC
from decimal import Decimal

from asyncmy.cursors import DictCursor
from asyncmy.errors import IntegrityError

from core.audit import record_audit_log
from core.circuit_breaker import RedisUnavailableError
from core.exceptions import AppException, ErrorCode
from core.security import revoke_all_user_tokens
from core.storage import delete_upload_files_safely
from schemas.common import KST, now_kst_iso
from schemas.years import YearView
from services.criteria_seed import OFFICIAL, seed
from services.student_purge import purge_expired_student_in_tx


@asynccontextmanager
async def transaction(conn, actor, action, year, ip_address, details, *, audit_target=None):
    await conn.autocommit(False)
    try:
        async with conn.cursor(cursor=DictCursor) as cur:
            yield cur
        target_type, target_id = audit_target(details) if audit_target else ("academic_years", year)
        await record_audit_log(
            conn,
            actor=actor,
            action_type=action,
            target_type=target_type,
            target_id=target_id,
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
    expected_900 = {re.sub(r"\s+", "", name): Decimal(score) for name, _, score in OFFICIAL}
    expected_400 = {
        "직업기초능력": Decimal("40.00"),
        "전문기술역량": Decimal("120.00"),
        "인성/직업의식": Decimal("80.00"),
        "인문학적소양": Decimal("80.00"),
        "외국어능력": Decimal("80.00"),
    }
    actual = {re.sub(r"\s+", "", str(a["name"] or "")): Decimal(a["max_score"]) for a in areas}
    if len(areas) != 5 or actual not in (expected_900, expected_400):
        raise AppException(ErrorCode.CONFLICT, "공식 5영역 설정을 완료한 뒤 활성화해야 합니다.")
    await cur.execute("SELECT policy_id FROM certification_policies WHERE year_id=%s FOR UPDATE", (year_id,))
    if not await cur.fetchone():
        raise AppException(ErrorCode.CONFLICT, "인증 정책이 없습니다.")
    await cur.execute(
        """SELECT area_id,grade,s_threshold_pct,a_threshold_pct,b_threshold_pct,
        s_min_score,a_min_score,b_min_score
        FROM area_grade_thresholds WHERE year_id=%s FOR UPDATE""",
        (year_id,),
    )
    rules = await cur.fetchall()
    max_by_area = {a["area_id"]: a["max_score"] for a in areas}

    def _valid_rule(rule):
        s_raw, a_raw, b_raw = rule.get("s_min_score"), rule.get("a_min_score"), rule.get("b_min_score")
        if s_raw is not None and a_raw is not None and b_raw is not None:
            max_score = max_by_area.get(rule["area_id"])
            return max_score is not None and 0 <= b_raw < a_raw < s_raw <= max_score
        return 0 <= rule["b_threshold_pct"] < rule["a_threshold_pct"] < rule["s_threshold_pct"] <= 100

    keys = {(r["area_id"], r["grade"]) for r in rules if _valid_rule(r)}
    if not {(a["area_id"], g) for a in areas for g in range(4)} <= keys:
        raise AppException(ErrorCode.CONFLICT, "공통 및 학년별 급간 설정이 필요합니다.")


async def create_year(conn, actor, body, ip_address, *, redis=None):
    details: dict[str, object] = {"year": body.year, "status": body.status}
    files_to_unlink: list[str] = []
    purged_uuids: list[str] = []
    async with transaction(
        conn, actor, "CREATE_YEAR", body.year, ip_address, details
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

        # 졸업 학년도로부터 2개 이상의 신규 학년도가 생성되면 해당 졸업생을 자동 파기한다.
        if body.status != "CLOSED":
            cutoff_grad_year = body.year - 2
            await cur.execute(
                """SELECT s.student_id, s.uuid
                FROM students s
                WHERE s.enrollment_status = 'GRADUATED'
                  AND COALESCE(s.is_deleted, FALSE) = FALSE
                  AND COALESCE(
                      (
                          SELECT MAX(ay.year)
                          FROM student_academic_records sar
                          JOIN academic_years ay ON ay.year_id = sar.year_id
                          WHERE sar.student_id = s.student_id
                      ),
                      YEAR(s.graduated_at)
                  ) <= %s
                FOR UPDATE""",
                (cutoff_grad_year,),
            )
            fetched = cur.fetchall()
            expired_graduates = (
                list(await fetched or [])
                if inspect.isawaitable(fetched)
                else (list(fetched) if isinstance(fetched, (list, tuple)) else [])
            )
            for stu in expired_graduates:
                suuid = stu.get("uuid")
                await purge_expired_student_in_tx(cur, int(stu["student_id"]), suuid, files_to_unlink)
                if suuid:
                    purged_uuids.append(str(suuid))
            if expired_graduates:
                details["purged_graduates"] = len(expired_graduates)

    if redis is not None:
        for suuid in purged_uuids:
            try:
                await revoke_all_user_tokens(redis, suuid)
            except (RedisUnavailableError, OSError, TimeoutError, RuntimeError):
                pass
    if files_to_unlink:
        await delete_upload_files_safely(files_to_unlink)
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


_DELETE_BLOCKERS: tuple[tuple[str, str, str], ...] = (
    ("student_academic_records", "SELECT 1 FROM student_academic_records WHERE year_id=%s LIMIT 1", "학생 학적 기록"),
    ("submissions", "SELECT 1 FROM submissions WHERE activity_year_id=%s LIMIT 1", "제출·인정 실적"),
    (
        "item_submissions",
        (
            "SELECT 1 FROM submissions s JOIN evaluation_items i ON i.item_id=s.item_id "
            "JOIN certification_areas a ON a.area_id=i.area_id WHERE a.year_id=%s LIMIT 1"
        ),
        "평가 항목 연동 실적",
    ),
    ("submission_import_batches", "SELECT 1 FROM submission_import_batches WHERE year_id=%s LIMIT 1", "실적 일괄 등록 이력"),
    ("merits", "SELECT 1 FROM merits WHERE year_id=%s LIMIT 1", "상벌점 기록"),
    ("volunteer_plans", "SELECT 1 FROM volunteer_plans WHERE year_id=%s LIMIT 1", "봉사 사전 계획"),
    ("volunteer_records", "SELECT 1 FROM volunteer_records WHERE year_id=%s LIMIT 1", "봉사활동 기록"),
    ("volunteer_import_entries", "SELECT 1 FROM volunteer_import_entries WHERE year_id=%s LIMIT 1", "봉사 엑셀 등록 이력"),
    ("certification_awards", "SELECT 1 FROM certification_awards WHERE year_id=%s LIMIT 1", "공식 수여 기록"),
    (
        "student_certification_snapshots",
        "SELECT 1 FROM student_certification_snapshots WHERE policy_year_id=%s LIMIT 1",
        "인증 스냅샷",
    ),
    ("student_attendance", "SELECT 1 FROM student_attendance WHERE year_id=%s LIMIT 1", "출결 현황 기록"),
)


async def delete_year(conn, actor, year, ip_address):
    details = {"year": year, "deleted": True}
    async with transaction(conn, actor, "DELETE_YEAR", year, ip_address, details) as cur:
        await cur.execute("SELECT year_id,status,is_activated FROM academic_years WHERE year=%s FOR UPDATE", (year,))
        row = await cur.fetchone()
        if not row:
            raise AppException(ErrorCode.NOT_FOUND)
        if row["status"] == "ACTIVE" or bool(row["is_activated"]):
            raise AppException(ErrorCode.CONFLICT, "활성(ACTIVE) 상태의 학년도는 삭제할 수 없습니다.")
        year_id = row["year_id"]
        details["previous_status"] = row["status"]

        await cur.execute(
            "SELECT batch_id FROM promotion_batches "
            "WHERE source_year_id=%s OR (target_year_id=%s AND status='CONFIRMED') LIMIT 1 FOR SHARE",
            (year_id, year_id),
        )
        if await cur.fetchone():
            raise AppException(ErrorCode.CONFLICT, "확정된 진급 이력 또는 다른 학년도의 원본으로 참조 중이라 삭제할 수 없습니다.")

        for _, query, label in _DELETE_BLOCKERS:
            await cur.execute(query, (year_id,))
            if await cur.fetchone():
                raise AppException(ErrorCode.CONFLICT, f"{label}이(가) 존재하는 학년도는 삭제할 수 없습니다.")

        # 복제된 기준·미확정(PREVIEW/CANCELLED) 진급 배치만 FK 안전 순서로 함께 정리합니다.
        await cur.execute(
            "DELETE FROM promotion_batches WHERE target_year_id=%s AND status IN ('PREVIEW','CANCELLED')",
            (year_id,),
        )
        await cur.execute(
            "DELETE sr FROM scoring_rules sr "
            "JOIN evaluation_items i ON i.item_id=sr.item_id "
            "JOIN certification_areas a ON a.area_id=i.area_id "
            "WHERE a.year_id=%s",
            (year_id,),
        )
        await cur.execute(
            "DELETE i FROM evaluation_items i "
            "JOIN certification_areas a ON a.area_id=i.area_id "
            "WHERE a.year_id=%s",
            (year_id,),
        )
        await cur.execute("DELETE FROM certification_areas WHERE year_id=%s", (year_id,))
        await cur.execute("DELETE FROM academic_years WHERE year_id=%s", (year_id,))
        if cur.rowcount != 1:
            raise AppException(ErrorCode.NOT_FOUND)
    return {"year": year, "deleted": True, "deleted_at": now_kst_iso()}
