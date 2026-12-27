"""학년도 생성 시각 및 단일 활성 연도 제약."""

from sqlalchemy import text

from alembic import context, op

revision = "0002_years"
down_revision = "0002_cert_policy_default_b"


def upgrade():
    offline = context.is_offline_mode()
    conn = None if offline else op.get_bind()
    has_column = False if offline else conn.execute(text(
        "SELECT COUNT(*) FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='academic_years' AND COLUMN_NAME='created_at'"
    )).scalar()
    if not has_column:
        op.execute("ALTER TABLE academic_years ADD COLUMN created_at DATETIME NULL")
    has_index = False if offline else conn.execute(text(
        "SELECT COUNT(*) FROM information_schema.STATISTICS "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='academic_years' AND INDEX_NAME='uq_single_active'"
    )).scalar()
    if not has_index:
        op.execute("""ALTER TABLE academic_years
            ADD UNIQUE INDEX uq_single_active ((CASE WHEN status='ACTIVE' THEN 1 ELSE NULL END))""")
    op.execute("ALTER TABLE academic_years MODIFY COLUMN created_at DATETIME NULL DEFAULT CURRENT_TIMESTAMP")


def downgrade():
    op.execute("ALTER TABLE academic_years DROP INDEX uq_single_active, DROP COLUMN created_at")
