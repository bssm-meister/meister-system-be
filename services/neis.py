"""Public school data and private, school-provisioned roster imports."""

import asyncio
import base64
import binascii
import json
import re
from datetime import datetime
from pathlib import Path

import httpx
from starlette.concurrency import run_in_threadpool

from core.config import get_settings
from core.exceptions import AppException, ErrorCode
from core.security_utils import safe_http_request
from services.account_imports import (
    MAX_BYTES,
    filter_roster_rows,
    import_accounts,
    parse_accounts,
    student_mismatch_reason,
)
from services.operations import operation, school_year
from services.partd_dates import kst_today

SCHOOL = "부산소프트웨어마이스터고등학교"
OFFICE = "C10"
INBOX = Path("/run/meister/neis")


async def fetch(resource, **params):
    key = get_settings().NEIS_API_KEY
    if not key or resource not in {"schoolInfo", "classInfo"}:
        raise AppException(ErrorCode.SERVICE_UNAVAILABLE, "나이스 조회 설정을 확인하세요.")
    try:
        async with asyncio.timeout(10):
            response = await safe_http_request(
                "GET",
                f"https://open.neis.go.kr/hub/{resource}",
                allowed_hosts=["open.neis.go.kr"],
                timeout=8,
                params={"KEY": key, "Type": "json", "pIndex": 1, "pSize": 1000, "ATPT_OFCDC_SC_CODE": OFFICE, **params},
            )
        response.raise_for_status()
        payload = response.json()
        if payload.get("RESULT", {}).get("CODE") == "INFO-200":
            return []
        rows = payload[resource][1]["row"]
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError
        return rows
    except (TimeoutError, httpx.HTTPError, ValueError, KeyError, TypeError, IndexError, AttributeError, AppException):
        raise AppException(ErrorCode.SERVICE_UNAVAILABLE, "나이스 응답을 확인할 수 없습니다.") from None


async def school_info(redis=None):
    key = "neis:school:v1"
    if redis is not None and (cached := await redis.get(key)):
        return json.loads(cached)
    rows = await fetch("schoolInfo", SCHUL_NM=SCHOOL)
    try:
        (school,) = [r for r in rows if r["SCHUL_NM"] == SCHOOL and r["ATPT_OFCDC_SC_CODE"] == OFFICE]
        if not all(isinstance(school[k], str) and school[k].strip() for k in ("SD_SCHUL_CODE", "ATPT_OFCDC_SC_NM")):
            raise ValueError
        info = {
            "school_code": school["SD_SCHUL_CODE"],
            "school_name": SCHOOL,
            "office_code": OFFICE,
            "office_name": school["ATPT_OFCDC_SC_NM"],
            "established_date": datetime.strptime(school["FOND_YMD"], "%Y%m%d").date().isoformat(),
            "api_status": "ONLINE",
        }
        if redis is not None:
            await redis.setex(key, 3600, json.dumps(info))
        return info
    except (KeyError, ValueError, TypeError):
        raise AppException(ErrorCode.SERVICE_UNAVAILABLE) from None


async def classes(year, grade, *, redis):
    key = f"neis:classes:v1:{year}"
    if cached := await redis.get(key):
        return [row for row in json.loads(cached) if grade is None or grade == row["grade"]]
    school = await school_info(redis)
    rows = await fetch("classInfo", SD_SCHUL_CODE=school["school_code"], AY=year)
    result = {}
    for row in rows:
        try:
            if row["SD_SCHUL_CODE"] != school["school_code"] or int(row["AY"]) != year:
                continue
            g = int(row["GRADE"])
            label = str(row["CLASS_NM"])
            number = int(re.search(r"(\d+)\s*반?$", label)[1])
            if g not in (1, 2, 3) or not 1 <= number <= 127:
                raise ValueError
            dept = row.get("DDDEP_NM") or ""
            name = label if label.endswith("반") else f"{label}반"
            if (g, number) in result and result[g, number]["class_name"] != f"{dept} {name}".strip():
                raise ValueError
            result[g, number] = {"year": year, "grade": g, "class_no": number, "class_name": f"{dept} {name}".strip()}
        except (KeyError, TypeError, ValueError):
            raise AppException(ErrorCode.SERVICE_UNAVAILABLE, "나이스 학급 정보를 확인하세요.") from None
    public_rows = [result[pair] for pair in sorted(result)]
    # Cache only the public API result. Counts and homeroom assignments are always live.
    await redis.setex(key, 300, json.dumps(public_rows))
    return [row for row in public_rows if grade is None or grade == row["grade"]]


async def enrich(cur, year_id, rows):
    await cur.execute(
        """SELECT r.grade,r.class,COUNT(*) n FROM student_academic_records r
        JOIN students s ON s.student_id=r.student_id LEFT JOIN users su ON su.uuid=s.uuid WHERE r.year_id=%s AND COALESCE(s.is_deleted,0)=0 AND COALESCE(su.is_deleted,0)=0
        AND (s.retention_until IS NULL OR s.retention_until>=%s) AND r.record_status NOT IN ('TRANSFERRED_OUT','DROPPED_OUT','LEAVE')
        GROUP BY r.grade,r.class""",
        (year_id, kst_today()),
    )
    counts = {(r["grade"], r["class"]): r["n"] for r in await cur.fetchall()}
    await cur.execute(
        """SELECT a.grade,a.class,t.name FROM teacher_yearly_assignments a
        JOIN teachers t ON t.teachers_id=a.teacher_id LEFT JOIN users u ON t.uuid=u.uuid
        WHERE COALESCE(u.is_deleted,0)=0 AND a.year_id=%s AND a.position='정담임'
        AND a.is_active=TRUE AND COALESCE(t.is_deleted,0)=0""",
        (year_id,),
    )
    teachers = {(r["grade"], r["class"]): r["name"] for r in await cur.fetchall()}
    for row in rows:
        key = (row["grade"], row["class_no"])
        row.update(homeroom_teacher=teachers.get(key), student_count=counts.get(key, 0))


def decode_xlsx(encoded):
    try:
        return base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise AppException(ErrorCode.INVALID_FILE_TYPE) from None


def roster(year):
    path = INBOX / f"{year}.xlsx"
    try:
        if not path.is_file() or path.is_symlink():
            raise AppException(ErrorCode.SERVICE_UNAVAILABLE, "해당 학년도의 나이스 명렬을 준비하세요.")
        with path.open("rb") as stream:
            return stream.read(MAX_BYTES + 1)
    except OSError:
        raise AppException(ErrorCode.SERVICE_UNAVAILABLE) from None


def read_inbox_if_exists(year: int) -> bytes | None:
    path = INBOX / f"{year}.xlsx"
    try:
        if not path.exists() or not path.is_file() or path.is_symlink():
            return None
        with path.open("rb") as stream:
            return stream.read(MAX_BYTES + 1)
    except OSError:
        return None


def _summarize_preview_items(items: list[dict]) -> dict:
    counts = {"NEW": 0, "CHANGED": 0, "MISMATCH": 0, "UNCHANGED": 0}
    for item in items:
        counts[item["status"]] += 1
    return {
        "total": len(items),
        "new_count": counts["NEW"],
        "changed_count": counts["CHANGED"],
        "mismatch_count": counts["MISMATCH"],
        "unchanged_count": counts["UNCHANGED"],
    }


async def _diff_roster_rows(cur, year: int, year_id: int, grade: int, class_no: int | None, rows) -> list[dict]:
    if not rows:
        return []
    uids = [r.student_uid for r in rows]
    roster_uids = {u.casefold() for u in uids}
    login_ids = [r.id for r in rows]
    emails = [r.email for r in rows]

    await cur.execute(
        """SELECT s.student_id,s.student_uid,s.name,s.email,s.enrollment_status,s.is_deleted,
        s.admission_year,u.id,u.role,u.email account_email,u.is_deleted disabled
        FROM students s LEFT JOIN users u ON u.uuid=s.uuid
        JOIN JSON_TABLE(%s,'$[*]' COLUMNS(uid VARCHAR(30) PATH '$')) AS roster
          ON s.student_uid=roster.uid COLLATE utf8mb4_unicode_ci""",
        (json.dumps(uids),),
    )
    by_uid = {r["student_uid"].casefold(): r for r in await cur.fetchall()}

    records_by_sid = {}
    if by_uid:
        sids = [r["student_id"] for r in by_uid.values()]
        await cur.execute(
            """SELECT r.student_id,r.department,r.grade,r.`class` AS class_no,r.number,r.record_status
            FROM student_academic_records r
            JOIN JSON_TABLE(%s,'$[*]' COLUMNS(sid INT PATH '$')) AS target
              ON r.student_id=target.sid
            WHERE r.year_id=%s""",
            (json.dumps(sids), year_id),
        )
        records_by_sid = {r["student_id"]: r for r in await cur.fetchall()}

    await cur.execute(
        """SELECT u.id, u.email FROM users u
        JOIN JSON_TABLE(%s,'$[*]' COLUMNS(val VARCHAR(255) PATH '$')) AS target
          ON u.id=target.val COLLATE utf8mb4_unicode_ci OR u.email=target.val COLLATE utf8mb4_unicode_ci""",
        (json.dumps(sorted(set(login_ids + emails))),),
    )
    existing_users = await cur.fetchall()
    existing_login_ids = {r["id"].casefold() for r in existing_users if r.get("id")}
    existing_emails = {r["email"].lower() for r in existing_users if r.get("email")}

    await cur.execute(
        """SELECT s.email FROM students s
        JOIN JSON_TABLE(%s,'$[*]' COLUMNS(val VARCHAR(255) PATH '$')) AS target
          ON s.email=target.val COLLATE utf8mb4_unicode_ci""",
        (json.dumps(emails),),
    )
    existing_emails.update(r["email"].lower() for r in await cur.fetchall() if r.get("email"))

    if class_no is None:
        await cur.execute(
            """SELECT s.student_uid, r.grade, r.`class` AS class_no, r.number
            FROM student_academic_records r
            JOIN students s ON s.student_id=r.student_id
            WHERE r.year_id=%s AND r.grade=%s
              AND r.record_status IN ('ACTIVE','TRANSFERRED_IN','RETAINED')""",
            (year_id, grade),
        )
    else:
        await cur.execute(
            """SELECT s.student_uid, r.grade, r.`class` AS class_no, r.number
            FROM student_academic_records r
            JOIN students s ON s.student_id=r.student_id
            WHERE r.year_id=%s AND r.grade=%s AND r.`class`=%s
              AND r.record_status IN ('ACTIVE','TRANSFERRED_IN','RETAINED')""",
            (year_id, grade, class_no),
        )
    by_seat = {
        (r["grade"], r["class_no"], r["number"]): r["student_uid"].casefold()
        for r in await cur.fetchall()
    }

    items = []
    for row in rows:
        uid_key = row.student_uid.casefold()
        current = by_uid.get(uid_key)
        record = records_by_sid.get(current["student_id"]) if current else None
        seat_owner = by_seat.get((row.grade, row.class_no, row.number))
        seat_conflict = seat_owner is not None and seat_owner != uid_key and seat_owner not in roster_uids

        item = {
            "student_uid": row.student_uid,
            "id": row.id,
            "name": row.name,
            "grade": row.grade,
            "class_no": row.class_no,
            "number": row.number,
            "current_grade": record["grade"] if record else None,
            "current_class_no": record["class_no"] if record else None,
            "current_number": record["number"] if record else None,
            "current_name": current["name"] if current else None,
            "reason": None,
        }

        if current is None:
            mismatch = student_mismatch_reason(None, None, row, year)
            if mismatch:
                item["status"] = "MISMATCH"
                item["reason"] = mismatch
            elif row.id.casefold() in existing_login_ids or row.email.lower() in existing_emails:
                item["status"] = "MISMATCH"
                item["reason"] = "이미 사용 중인 아이디 또는 이메일입니다."
            elif seat_conflict:
                item["status"] = "MISMATCH"
                item["reason"] = "이미 다른 학생에게 배정된 학급 번호입니다."
            else:
                item["status"] = "NEW"
        else:
            mismatch = student_mismatch_reason(current, record, row, year)
            if mismatch:
                item["status"] = "MISMATCH"
                item["reason"] = mismatch
            elif seat_conflict:
                item["status"] = "MISMATCH"
                item["reason"] = "이미 다른 학생에게 배정된 학급 번호입니다."
            else:
                changes = []
                if record is None:
                    changes.append("신규 학년도 학적 배정")
                else:
                    if current["name"] != row.name:
                        changes.append("이름 변경")
                    if record["class_no"] != row.class_no:
                        changes.append("반 변경")
                    if record["number"] != row.number:
                        changes.append("번호 변경")
                    if row.department is not None and record.get("department") != row.department:
                        changes.append("학과 변경")
                if changes:
                    item["status"] = "CHANGED"
                    item["reason"] = ", ".join(changes)
                else:
                    item["status"] = "UNCHANGED"
        items.append(item)
    return items


async def preview_students(actor, ip, body, data=None, *, roster_source="UPLOAD"):
    if data is None:
        if body.roster_base64:
            data = decode_xlsx(body.roster_base64)
            roster_source = "UPLOAD"
        else:
            data = await asyncio.to_thread(roster, body.year)
            roster_source = "INBOX"
    parsed = await run_in_threadpool(parse_accounts, data, True)
    rows = filter_roster_rows(parsed, body.grade, body.class_no)
    async with operation(
        actor,
        ip,
        "NEIS_PREVIEW",
        "STUDENT",
        body.year,
        {"grade": body.grade, "class_no": body.class_no, "roster_source": roster_source},
    ) as (_, cur):
        target = await school_year(cur, body.year)
        items = await _diff_roster_rows(cur, target["year"], target["year_id"], body.grade, body.class_no, rows)
    return {
        "year": target["year"],
        "grade": body.grade,
        "class_no": body.class_no,
        "roster_source": roster_source,
        "summary": _summarize_preview_items(items),
        "items": items,
    }


async def preview_class_students(actor, ip, year, grade, class_no):
    async with operation(actor, ip, "NEIS_CLASS_PREVIEW", "ACADEMIC_YEAR", year) as (_, cur):
        target = await school_year(cur, year)
    inbox_data = await asyncio.to_thread(read_inbox_if_exists, target["year"])
    if inbox_data is not None:
        parsed = await run_in_threadpool(parse_accounts, inbox_data, True)
        rows = filter_roster_rows(parsed, grade, class_no)
        async with operation(
            actor,
            ip,
            "NEIS_PREVIEW",
            "STUDENT",
            target["year"],
            {"grade": grade, "class_no": class_no, "roster_source": "INBOX"},
        ) as (_, cur):
            items = await _diff_roster_rows(cur, target["year"], target["year_id"], grade, class_no, rows)
        roster_source = "INBOX"
    else:
        async with operation(
            actor,
            ip,
            "NEIS_PREVIEW",
            "STUDENT",
            target["year"],
            {"grade": grade, "class_no": class_no, "roster_source": "DB_ONLY"},
        ) as (_, cur):
            await cur.execute(
                """SELECT s.student_uid, u.id, s.name, r.grade, r.`class` AS class_no, r.number
                FROM student_academic_records r
                JOIN students s ON s.student_id=r.student_id
                JOIN users u ON u.uuid=s.uuid
                WHERE r.year_id=%s AND r.grade=%s AND r.`class`=%s
                  AND COALESCE(s.is_deleted,0)=0 AND COALESCE(u.is_deleted,0)=0
                  AND r.record_status IN ('ACTIVE','TRANSFERRED_IN','RETAINED')
                ORDER BY r.number, s.student_id""",
                (target["year_id"], grade, class_no),
            )
            db_rows = await cur.fetchall()
        items = [
            {
                "student_uid": r["student_uid"],
                "id": r["id"],
                "name": r["name"],
                "grade": r["grade"],
                "class_no": r["class_no"],
                "number": r["number"],
                "status": "UNCHANGED",
                "current_grade": r["grade"],
                "current_class_no": r["class_no"],
                "current_number": r["number"],
                "current_name": r["name"],
                "reason": None,
            }
            for r in db_rows
        ]
        roster_source = "DB_ONLY"
    return {
        "year": target["year"],
        "grade": grade,
        "class_no": class_no,
        "roster_source": roster_source,
        "summary": _summarize_preview_items(items),
        "items": items,
    }


async def sync_students(actor, ip, body, progress=None, *, redis, request):
    if body.dry_run:
        preview = await preview_students(actor, ip, body)
        return {
            "synced_count": 0,
            "updated_students": preview["summary"]["changed_count"],
            "new_students": preview["summary"]["new_count"],
            "dry_run": True,
            "summary": preview["summary"],
            "items": preview["items"],
        }
    data = decode_xlsx(body.roster_base64) if body.roster_base64 else await asyncio.to_thread(roster, body.year)
    return await import_accounts(actor, ip, data, body.year, body, progress, redis=redis, request=request)
