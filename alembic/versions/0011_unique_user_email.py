"""Enforce case-insensitive uniqueness on active users.email via generated column."""

from sqlalchemy import text

from alembic import context, op

revision = "0011_unique_user_email"
down_revision = "0010_volunteer_goal_hours"

_ADD_COLUMN_AND_UNIQUE_SQL = (
    "ALTER TABLE users "
    "ADD COLUMN email_active VARCHAR(320) "
    "GENERATED ALWAYS AS (IF(is_deleted = 0, LOWER(NULLIF(TRIM(email), '')), NULL)) STORED, "
    "ADD CONSTRAINT UQ_users_email_active UNIQUE (email_active)"
)
_DROP_UNIQUE_AND_COLUMN_SQL = (
    "ALTER TABLE users "
    "DROP INDEX UQ_users_email_active, "
    "DROP COLUMN email_active"
)


def _has_column() -> bool:
    result = op.get_bind().execute(
        text(
            "SELECT 1 FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='users' "
            "AND COLUMN_NAME='email_active' LIMIT 1"
        )
    )
    return result.first() is not None


def _has_constraint() -> bool:
    result = op.get_bind().execute(
        text(
            "SELECT 1 FROM information_schema.TABLE_CONSTRAINTS "
            "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='users' "
            "AND CONSTRAINT_NAME='UQ_users_email_active' AND CONSTRAINT_TYPE='UNIQUE' LIMIT 1"
        )
    )
    return result.first() is not None


def upgrade():
    if context.is_offline_mode():
        op.execute(_ADD_COLUMN_AND_UNIQUE_SQL)
        return
    if not _has_column():
        op.execute(
            "ALTER TABLE users "
            "ADD COLUMN email_active VARCHAR(320) "
            "GENERATED ALWAYS AS (IF(is_deleted = 0, LOWER(NULLIF(TRIM(email), '')), NULL)) STORED"
        )
    if not _has_constraint():
        op.execute("ALTER TABLE users ADD CONSTRAINT UQ_users_email_active UNIQUE (email_active)")


def downgrade():
    if context.is_offline_mode():
        op.execute(_DROP_UNIQUE_AND_COLUMN_SQL)
        return
    if _has_constraint():
        op.execute("ALTER TABLE users DROP INDEX UQ_users_email_active")
    if _has_column():
        op.execute("ALTER TABLE users DROP COLUMN email_active")
