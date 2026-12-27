"""Persist issued graduation certificates and their assessment snapshots."""

import sqlalchemy as sa
from sqlalchemy import text

from alembic import context, op

revision = "0006_certification_awards"
down_revision = "0005_area_description"


def table_exists():
    return op.get_bind().execute(text(
        "SELECT COUNT(*) FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='certification_awards'"
    )).scalar()


def upgrade():
    if context.is_offline_mode() or not table_exists():
        op.create_table(
            "certification_awards",
            sa.Column("award_id", sa.BigInteger(), primary_key=True, autoincrement=True),
            sa.Column("student_id", sa.Integer(), sa.ForeignKey("students.student_id"), nullable=False),
            sa.Column("year_id", sa.Integer(), sa.ForeignKey("academic_years.year_id"), nullable=False),
            sa.Column("serial_no", sa.String(100), unique=True, nullable=True),
            sa.Column("award_date", sa.Date(), nullable=False),
            sa.Column("awarded_by_uuid", sa.String(36), sa.ForeignKey("users.uuid"), nullable=False),
            sa.Column("assessment_json", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.UniqueConstraint("student_id", name="uq_certification_awards_student"),
            mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_unicode_ci",
        )


def downgrade():
    if context.is_offline_mode() or table_exists():
        op.drop_table("certification_awards")
