"""Allow configurable volunteer graduation_goal_hours (0.5..999.5, default 85)."""

from sqlalchemy import text

from alembic import context, op

revision = "0010_volunteer_goal_hours"
down_revision = "0009_student_attendance"

_DROP_SQL = "ALTER TABLE volunteer_criteria DROP CHECK ck_volunteer_criteria_bounds"
_ADD_NEW_SQL = (
    "ALTER TABLE volunteer_criteria ADD CONSTRAINT ck_volunteer_criteria_bounds CHECK ("
    "graduation_goal_hours>0 AND graduation_goal_hours<=999.5 "
    "AND weekday_daily_cap_hours>0 AND weekday_daily_cap_hours<=2 "
    "AND weekday_max_special_cap_hours>=weekday_daily_cap_hours AND weekday_max_special_cap_hours<=8 "
    "AND holiday_daily_cap_hours>=weekday_daily_cap_hours AND holiday_daily_cap_hours<=8 "
    "AND assistant_semester_cap_hours>0 AND assistant_semester_cap_hours<=20)"
)
_ADD_OLD_SQL = (
    "ALTER TABLE volunteer_criteria ADD CONSTRAINT ck_volunteer_criteria_bounds CHECK ("
    "graduation_goal_hours=85 "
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


def upgrade():
    if context.is_offline_mode() or _has_constraint():
        op.execute(_DROP_SQL)
    op.execute(_ADD_NEW_SQL)


def downgrade():
    if context.is_offline_mode() or _has_constraint():
        op.execute(_DROP_SQL)
    op.execute(_ADD_OLD_SQL)
