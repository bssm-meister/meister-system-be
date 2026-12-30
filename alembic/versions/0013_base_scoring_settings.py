"""Add configurable attendance and volunteer base scoring settings to volunteer_criteria."""

from sqlalchemy import text

from alembic import op

revision = "0013_base_scoring_settings"
down_revision = "0012_volunteer_grade_goals"

_MIGRATIONS = (
    (
        "attendance_base_score",
        "ALTER TABLE volunteer_criteria ADD COLUMN attendance_base_score DECIMAL(5,2) NULL DEFAULT NULL",
        "ALTER TABLE volunteer_criteria DROP COLUMN attendance_base_score",
    ),
    (
        "attendance_absence_penalty",
        "ALTER TABLE volunteer_criteria ADD COLUMN attendance_absence_penalty DECIMAL(5,2) NULL DEFAULT NULL",
        "ALTER TABLE volunteer_criteria DROP COLUMN attendance_absence_penalty",
    ),
    (
        "attendance_minor_penalty",
        "ALTER TABLE volunteer_criteria ADD COLUMN attendance_minor_penalty DECIMAL(5,2) NULL DEFAULT NULL",
        "ALTER TABLE volunteer_criteria DROP COLUMN attendance_minor_penalty",
    ),
    (
        "volunteer_cert_max_hours",
        "ALTER TABLE volunteer_criteria ADD COLUMN volunteer_cert_max_hours DECIMAL(5,2) NULL DEFAULT NULL",
        "ALTER TABLE volunteer_criteria DROP COLUMN volunteer_cert_max_hours",
    ),
    (
        "volunteer_rate_per_hour",
        "ALTER TABLE volunteer_criteria ADD COLUMN volunteer_rate_per_hour DECIMAL(5,2) NULL DEFAULT NULL",
        "ALTER TABLE volunteer_criteria DROP COLUMN volunteer_rate_per_hour",
    ),
)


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


def upgrade() -> None:
    for col, add_sql, _ in _MIGRATIONS:
        if not _has_column(col):
            op.execute(add_sql)


def downgrade() -> None:
    for col, _, drop_sql in reversed(_MIGRATIONS):
        if _has_column(col):
            op.execute(drop_sql)
