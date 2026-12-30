"""Add cohort_scoring_policies JSON column to volunteer_criteria for admission-year branching."""

from sqlalchemy import text

from alembic import op

revision = "0014_cohort_scoring_policies"
down_revision = "0013_base_scoring_settings"

_COL_NAME = "cohort_scoring_policies"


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
    if not _has_column(_COL_NAME):
        op.execute("ALTER TABLE volunteer_criteria ADD COLUMN cohort_scoring_policies JSON NULL DEFAULT NULL")


def downgrade() -> None:
    if _has_column(_COL_NAME):
        op.execute("ALTER TABLE volunteer_criteria DROP COLUMN cohort_scoring_policies")
