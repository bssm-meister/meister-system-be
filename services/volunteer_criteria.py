"""연도별 봉사 상한. DB가 SSOT이며 미설정 연도는 공식 기본값을 사용합니다."""

import json
from decimal import Decimal

from asyncmy.cursors import DictCursor

from core.exceptions import AppException, ErrorCode
from schemas.volunteer_statistics import GRADUATION_HOURS, CohortScoringPolicy, CriteriaUpdate, CriteriaView
from services.calculator import parse_rule_config, resolve_cohort_scoring_policy
from services.volunteer_access import lock_actor
from services.volunteer_audit import audit_plan
from services.volunteer_db import plan_transaction

DEFAULTS = {
    "graduation_goal_hours": GRADUATION_HOURS,
    "grade_1_goal_hours": None,
    "grade_2_goal_hours": None,
    "grade_3_goal_hours": None,
    "weekday_daily_cap_hours": Decimal(2),
    "weekday_max_special_cap_hours": Decimal(8),
    "holiday_daily_cap_hours": Decimal(8),
    "assistant_semester_cap_hours": Decimal(20),
    "attendance_base_score": Decimal(10),
    "attendance_absence_penalty": Decimal(1),
    "attendance_minor_penalty": Decimal("0.2"),
    "volunteer_cert_max_hours": Decimal(80),
    "volunteer_rate_per_hour": Decimal("0.3"),
    "cohort_scoring_policies": {},
}


def goal_for_grade(limits: dict, grade: int | None = None) -> Decimal:
    """학년별 목표 봉사시간(미설정 시 기본 graduation_goal_hours)을 반환합니다."""
    if grade in (1, 2, 3):
        val = limits.get(f"grade_{grade}_goal_hours")
        if val is not None:
            return Decimal(str(val))
    base = limits.get("graduation_goal_hours")
    return Decimal(str(base)) if base is not None else GRADUATION_HOURS


def _build_cohort_policies_view(year: int, limits: dict) -> dict[str, CohortScoringPolicy]:
    raw_saved = parse_rule_config(limits.get("cohort_scoring_policies"))
    keys = {str(year), str(year - 1), str(year - 2)}
    keys.update(k for k in raw_saved if isinstance(k, str) and k.isdigit())
    result: dict[str, CohortScoringPolicy] = {}
    for key in sorted(keys, key=int, reverse=True):
        resolved = resolve_cohort_scoring_policy(int(key), limits=limits)
        result[key] = CohortScoringPolicy(**resolved)
    return result


def _serialize_cohort_policies(policies: dict[str, CohortScoringPolicy] | None) -> str | None:
    if policies is None:
        return None
    payload = {key: val.model_dump(mode="json") for key, val in policies.items()}
    return json.dumps(payload, ensure_ascii=False)


def _to_criteria_view(year: int, limits: dict) -> CriteriaView:
    base = limits["graduation_goal_hours"]
    return CriteriaView(
        year=year,
        graduation_goal_hours=base,
        grade_1_goal_hours=limits.get("grade_1_goal_hours") or base,
        grade_2_goal_hours=limits.get("grade_2_goal_hours") or base,
        grade_3_goal_hours=limits.get("grade_3_goal_hours") or base,
        weekday_daily_cap_hours=limits["weekday_daily_cap_hours"],
        weekday_max_special_cap_hours=limits["weekday_max_special_cap_hours"],
        holiday_daily_cap_hours=limits["holiday_daily_cap_hours"],
        assistant_semester_cap_hours=limits["assistant_semester_cap_hours"],
        attendance_base_score=limits.get("attendance_base_score") if limits.get("attendance_base_score") is not None else DEFAULTS["attendance_base_score"],
        attendance_absence_penalty=limits.get("attendance_absence_penalty") if limits.get("attendance_absence_penalty") is not None else DEFAULTS["attendance_absence_penalty"],
        attendance_minor_penalty=limits.get("attendance_minor_penalty") if limits.get("attendance_minor_penalty") is not None else DEFAULTS["attendance_minor_penalty"],
        volunteer_cert_max_hours=limits.get("volunteer_cert_max_hours") if limits.get("volunteer_cert_max_hours") is not None else DEFAULTS["volunteer_cert_max_hours"],
        volunteer_rate_per_hour=limits.get("volunteer_rate_per_hour") if limits.get("volunteer_rate_per_hour") is not None else DEFAULTS["volunteer_rate_per_hour"],
        cohort_scoring_policies=_build_cohort_policies_view(year, limits),
    )


async def read_limits(conn, year_id):
    if year_id is None:
        return dict(DEFAULTS)
    async with conn.cursor(cursor=DictCursor) as cur:
        await cur.execute(
            """SELECT graduation_goal_hours,grade_1_goal_hours,grade_2_goal_hours,grade_3_goal_hours,
            weekday_daily_cap_hours,weekday_max_special_cap_hours,holiday_daily_cap_hours,assistant_semester_cap_hours,
            attendance_base_score,attendance_absence_penalty,attendance_minor_penalty,
            volunteer_cert_max_hours,volunteer_rate_per_hour,cohort_scoring_policies
            FROM volunteer_criteria WHERE year_id=%s FOR SHARE""",
            (year_id,),
        )
        row = await cur.fetchone()
    if not row:
        return dict(DEFAULTS)
    parsed_cohorts = parse_rule_config(row.get("cohort_scoring_policies"))
    return {
        **DEFAULTS,
        **row,
        "cohort_scoring_policies": parsed_cohorts,
    }


async def get_criteria(conn, actor, *, year=None, request=None):
    async with plan_transaction(conn):
        async with conn.cursor(cursor=DictCursor) as cur:
            await cur.execute(
                """SELECT year_id,year FROM academic_years WHERE
                (%s IS NULL AND status='ACTIVE') OR year=%s ORDER BY year DESC LIMIT 1""",
                (year, year),
            )
            row = await cur.fetchone()
        if row is None:
            raise AppException(ErrorCode.NOT_FOUND)
        result = _to_criteria_view(row["year"], await read_limits(conn, row["year_id"]))
        await audit_plan(conn, actor, "VOLUNTEER_CRITERIA_READ", row["year_id"], request=request)
        return result


async def set_criteria(conn, actor, payload: CriteriaUpdate, *, request=None):
    if actor.role != "admin":
        raise AppException(ErrorCode.FORBIDDEN)
    async with plan_transaction(conn):
        # 배타적 연도 잠금은 모든 봉사 쓰기의 연도 SHARE보다 먼저 획득합니다.
        async with conn.cursor(cursor=DictCursor) as cur:
            await cur.execute(
                "SELECT year_id,year,status FROM academic_years WHERE year=%s FOR UPDATE", (payload.year,)
            )
            year = await cur.fetchone()
            if year is None:
                raise AppException(ErrorCode.NOT_FOUND)
            if year["status"] != "ACTIVE":
                raise AppException(ErrorCode.INACTIVE_YEAR)
            await lock_actor(conn, actor)
            before = await read_limits(conn, year["year_id"])
            cohort_json = _serialize_cohort_policies(payload.cohort_scoring_policies)
            values = (
                payload.total_target_hours,
                payload.grade_1_target_hours,
                payload.grade_2_target_hours,
                payload.grade_3_target_hours,
                payload.weekday_max_hours,
                payload.weekday_reason_max_hours,
                payload.holiday_max_hours,
                payload.semester_assistant_max_hours,
                payload.attendance_base_score,
                payload.attendance_absence_penalty,
                payload.attendance_minor_penalty,
                payload.volunteer_cert_max_hours,
                payload.volunteer_rate_per_hour,
                cohort_json,
            )
            await cur.execute(
                """INSERT INTO volunteer_criteria
                (year_id,graduation_goal_hours,grade_1_goal_hours,grade_2_goal_hours,grade_3_goal_hours,
                 weekday_daily_cap_hours,weekday_max_special_cap_hours,
                 holiday_daily_cap_hours,assistant_semester_cap_hours,
                 attendance_base_score,attendance_absence_penalty,attendance_minor_penalty,
                 volunteer_cert_max_hours,volunteer_rate_per_hour,cohort_scoring_policies)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON DUPLICATE KEY UPDATE graduation_goal_hours=VALUES(graduation_goal_hours),
                 grade_1_goal_hours=VALUES(grade_1_goal_hours),
                 grade_2_goal_hours=VALUES(grade_2_goal_hours),
                 grade_3_goal_hours=VALUES(grade_3_goal_hours),
                 weekday_daily_cap_hours=VALUES(weekday_daily_cap_hours),
                 weekday_max_special_cap_hours=VALUES(weekday_max_special_cap_hours),
                 holiday_daily_cap_hours=VALUES(holiday_daily_cap_hours),
                 assistant_semester_cap_hours=VALUES(assistant_semester_cap_hours),
                 attendance_base_score=COALESCE(VALUES(attendance_base_score),attendance_base_score),
                 attendance_absence_penalty=COALESCE(VALUES(attendance_absence_penalty),attendance_absence_penalty),
                 attendance_minor_penalty=COALESCE(VALUES(attendance_minor_penalty),attendance_minor_penalty),
                 volunteer_cert_max_hours=COALESCE(VALUES(volunteer_cert_max_hours),volunteer_cert_max_hours),
                 volunteer_rate_per_hour=COALESCE(VALUES(volunteer_rate_per_hour),volunteer_rate_per_hour),
                 cohort_scoring_policies=COALESCE(VALUES(cohort_scoring_policies),cohort_scoring_policies)""",
                (year["year_id"], *values),
            )
        after = await read_limits(conn, year["year_id"])
        await audit_plan(
            conn,
            actor,
            "VOLUNTEER_CRITERIA_UPDATE",
            year["year_id"],
            request=request,
            details={"before": before, "after": after},
        )
        return _to_criteria_view(year["year"], after)
