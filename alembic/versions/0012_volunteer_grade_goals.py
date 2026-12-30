"""Add grade-specific volunteer goal hours (grade_1_goal_hours, grade_2_goal_hours, grade_3_goal_hours)."""

from sqlalchemy import text

from alembic import context, op

revision = "0012_volunteer_grade_goals"
down_revision = "0011_unique_user_email"

_DROP_CK = "ALTER TABLE volunteer_criteria DROP CHECK ck_volunteer_criteria_bounds"
_ADD_COLS = (
    "ALTER TABLE volunteer_criteria "
    "ADD COLUMN grade_1_goal_hours DECIMAL(5,2) NULL DEFAULT NULL AFTER graduation_goal_hours, "
    "ADD COLUMN grade_2_goal_hours DECIMAL(5,2) NULL DEFAULT NULL AFTER grade_1_goal_hours, "
    "ADD COLUMN grade_3_goal_hours DECIMAL(5,2) NULL DEFAULT NULL AFTER grade_2_goal_hours"
)
_DROP_COLS = (
    "ALTER TABLE volunteer_criteria "
    "DROP COLUMN grade_3_goal_hours, "
    "DROP COLUMN grade_2_goal_hours, "
    "DROP COLUMN grade_1_goal_hours"
)
_ADD_NEW_CK = (
    "ALTER TABLE volunteer_criteria ADD CONSTRAINT ck_volunteer_criteria_bounds CHECK ("
    "graduation_goal_hours>0 AND graduation_goal_hours<=999.5 "
    "AND (grade_1_goal_hours IS NULL OR (grade_1_goal_hours>0 AND grade_1_goal_hours<=999.5)) "
    "AND (grade_2_goal_hours IS NULL OR (grade_2_goal_hours>0 AND grade_2_goal_hours<=999.5)) "
    "AND (grade_3_goal_hours IS NULL OR (grade_3_goal_hours>0 AND grade_3_goal_hours<=999.5)) "
    "AND weekday_daily_cap_hours>0 AND weekday_daily_cap_hours<=2 "
    "AND weekday_max_special_cap_hours>=weekday_daily_cap_hours AND weekday_max_special_cap_hours<=8 "
    "AND holiday_daily_cap_hours>=weekday_daily_cap_hours AND holiday_daily_cap_hours<=8 "
    "AND assistant_semester_cap_hours>0 AND assistant_semester_cap_hours<=20)"
)
_ADD_OLD_CK = (
    "ALTER TABLE volunteer_criteria ADD CONSTRAINT ck_volunteer_criteria_bounds CHECK ("
    "graduation_goal_hours>0 AND graduation_goal_hours<=999.5 "
    "AND weekday_daily_cap_hours>0 AND weekday_daily_cap_hours<=2 "
    "AND weekday_max_special_cap_hours>=weekday_daily_cap_hours AND weekday_max_special_cap_hours<=8 "
    "AND holiday_daily_cap_hours>=weekday_daily_cap_hours AND holiday_daily_cap_hours<=8 "
    "AND assistant_semester_cap_hours>0 AND assistant_semester_cap_hours<=20)"
)


def _has_constraint() -> bool:
    result = op.get_bind().execute(
        text(
            "SELECT 1 FROM information_schema.TABLE_CONSTRAINTS "
            "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='volunteer_criteria' "
            "AND CONSTRAINT_NAME='ck_volunteer_criteria_bounds' AND CONSTRAINT_TYPE='CHECK' LIMIT 1"
        )
    )
    return result.first() is not None


def _has_column(name: str) -> bool:
    result = op.get_bind().execute(
        text(
            "SELECT 1 FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='volunteer_criteria' "
            "AND COLUMN_NAME=:col LIMIT 1"
        ),
        {"col": name},
    )
    return result.first() is not None


def upgrade():
    if context.is_offline_mode() or _has_constraint():
        op.execute(_DROP_CK)
    if context.is_offline_mode() or not _has_column("grade_1_goal_hours"):
        op.execute(_ADD_COLS)
    op.execute(_ADD_NEW_CK)


def downgrade():
    if context.is_offline_mode() or _has_constraint():
        op.execute(_DROP_CK)
    if context.is_offline_mode() or _has_column("grade_1_goal_hours"):
        op.execute(_DROP_COLS)
    op.execute(_ADD_OLD_CK)
