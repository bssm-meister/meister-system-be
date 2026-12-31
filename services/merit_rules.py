"""연도별 생활규정. 삭제는 비활성화하며 기부여 내역은 변경하지 않습니다."""

import re
from decimal import Decimal

from asyncmy.cursors import DictCursor
from asyncmy.errors import IntegrityError

from core.exceptions import AppException, ErrorCode
from schemas.points import RuleBatchDeleteResult, RuleView
from services.partc_scope import academic_year
from services.volunteer_access import lock_actor
from services.volunteer_audit import audit_plan
from services.volunteer_db import plan_transaction
from services.volunteer_plans import _active_year

_RANGE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[~∼–]\s*(\d+(?:\.\d+)?)\s*점?")
_EXTRA_RE = re.compile(r"최대\s*(\d+(?:\.\d+)?)\s*점\s*(?:까지)?\s*추가")
_PER_PERIOD_RE = re.compile(r"교시당\s*(\d+(?:\.\d+)?)\s*점")


def rule_point_range(default_points, description: str | None) -> tuple[Decimal, Decimal, Decimal] | None:
    """description의 범위/추가/교시당 표기에서 (min_abs, max_abs, step_abs)를 반환합니다."""
    if not description:
        return None
    base = abs(Decimal(str(default_points)))
    if m := _RANGE_RE.search(description):
        lo, hi = Decimal(m.group(1)), Decimal(m.group(2))
        if lo > hi:
            lo, hi = hi, lo
        if lo > 0 and hi > lo:
            step = Decimal(1) if lo == int(lo) and hi == int(hi) else Decimal("0.5")
            return (lo, hi, step)
    if m := _EXTRA_RE.search(description):
        extra = Decimal(m.group(1))
        if extra > 0:
            step = Decimal(1) if base == int(base) and extra == int(extra) else Decimal("0.5")
            return (base, base + extra, step)
    if m := _PER_PERIOD_RE.search(description):
        unit = Decimal(m.group(1))
        if unit > 0:
            return (unit, unit * Decimal(10), unit)
    return None


def validate_sign(kind, points):
    if (kind == "MERIT" and points <= 0) or (kind == "DEMERIT" and points >= 0):
        raise AppException(ErrorCode.INVALID_POINT_SIGN)


async def fetch_rule(conn, rule_id):
    async with conn.cursor(cursor=DictCursor) as cur:
        await cur.execute(
            """SELECT r.rule_id AS id,ay.year,r.rule_code AS code,r.title AS name,
          r.type,r.default_points AS points,r.description,r.related_area,r.is_active FROM merit_rules r
          JOIN academic_years ay ON ay.year_id=r.year_id WHERE r.rule_id=%s FOR UPDATE""",
            (rule_id,),
        )
        row = await cur.fetchone()
    if row is None:
        raise AppException(ErrorCode.NOT_FOUND)
    return row


async def list_rules(conn, actor, *, year=None, kind=None, is_active=True, include_inactive=False, request=None):
    async with plan_transaction(conn):
        ay = await academic_year(conn, year)
        async with conn.cursor(cursor=DictCursor) as cur:
            await cur.execute(
                """SELECT rule_id AS id,%s AS year,rule_code AS code,title AS name,type,
                default_points AS points,description,related_area,is_active FROM merit_rules WHERE year_id=%s
                AND (%s IS NULL OR type=%s) AND (%s OR is_active=%s) ORDER BY display_order,rule_id LIMIT 1000""",
                (ay["year"], ay["year_id"], kind, kind, include_inactive, is_active),
            )
            rows = await cur.fetchall()
        await audit_plan(
            conn,
            actor,
            "MERIT_RULE_LIST",
            None,
            request=request,
            target_type="MERIT_RULE",
            details={"count": len(rows)},
        )
        return [RuleView.model_validate(r) for r in rows]


async def mutate_rule(conn, actor, *, payload=None, rule_id=None, delete=False, request=None):
    if actor.role != "admin":
        raise AppException(ErrorCode.FORBIDDEN)
    async with plan_transaction(conn):
        year = await _active_year(conn)
        await lock_actor(conn, actor)
        old = None
        if rule_id is not None:
            old = await fetch_rule(conn, rule_id)
            if old["year"] != year["year"]:
                raise AppException(ErrorCode.INACTIVE_YEAR)
        row = (
            {**old, **payload.model_dump(exclude_unset=True)}
            if old and payload
            else ({**old, "is_active": False} if delete else payload.model_dump())
        )
        validate_sign(row["type"], row["points"])
        hard_deleted = False
        try:
            async with conn.cursor(cursor=DictCursor) as cur:
                if rule_id is None:
                    await cur.execute(
                        """INSERT INTO merit_rules
                        (year_id,rule_code,type,category,title,default_points,description,related_area,is_active)
                        VALUES (%s,%s,%s,'생활규정',%s,%s,%s,%s,%s)""",
                        (
                            year["year_id"],
                            row["code"],
                            row["type"],
                            row["name"],
                            row["points"],
                            row.get("description"),
                            row["related_area"],
                            row["is_active"],
                        ),
                    )
                    rule_id = int(cur.lastrowid)
                elif delete:
                    await cur.execute(
                        "DELETE FROM merit_rules WHERE rule_id=%s AND year_id=%s",
                        (rule_id, year["year_id"]),
                    )
                    hard_deleted = True
                else:
                    await cur.execute(
                        """UPDATE merit_rules SET title=%s,type=%s,default_points=%s,
                        description=%s,related_area=%s,is_active=%s WHERE rule_id=%s AND year_id=%s""",
                        (
                            row["name"],
                            row["type"],
                            row["points"],
                            row.get("description"),
                            row["related_area"],
                            row["is_active"],
                            rule_id,
                            year["year_id"],
                        ),
                    )
        except IntegrityError as exc:
            if exc.args and exc.args[0] == 1062:
                raise AppException(ErrorCode.CONFLICT) from exc
            raise
        after = {**old, "is_active": False} if hard_deleted else await fetch_rule(conn, rule_id)
        await audit_plan(
            conn,
            actor,
            "MERIT_RULE_DELETE" if delete else "MERIT_RULE_SAVE",
            rule_id,
            request=request,
            target_type="MERIT_RULE",
            details={
                "before": {k: old[k] for k in ("type", "points", "is_active", "related_area")} if old else None,
                "after": {k: after[k] for k in ("type", "points", "is_active", "related_area")},
            },
        )
        return RuleView.model_validate(after)


async def delete_rules_batch(conn, actor, rule_ids: list[int], *, request=None) -> RuleBatchDeleteResult:
    if actor.role != "admin":
        raise AppException(ErrorCode.FORBIDDEN)
    unique_ids = list(dict.fromkeys(rule_ids))
    if not unique_ids:
        return RuleBatchDeleteResult(deleted_count=0)
    async with plan_transaction(conn):
        year = await _active_year(conn)
        await lock_actor(conn, actor)
        async with conn.cursor(cursor=DictCursor) as cur:
            await cur.executemany(
                "DELETE FROM merit_rules WHERE rule_id=%s AND year_id=%s",
                [(rid, year["year_id"]) for rid in unique_ids],
            )
            deleted_count = int(cur.rowcount or 0)
        await audit_plan(
            conn,
            actor,
            "MERIT_RULE_BATCH_DELETE",
            None,
            request=request,
            target_type="MERIT_RULE",
            details={"requested_count": len(unique_ids), "deleted_count": deleted_count},
        )
        return RuleBatchDeleteResult(deleted_count=deleted_count)
