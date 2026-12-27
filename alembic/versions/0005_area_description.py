"""영역 설명 저장 및 최신 SQL 초기화와의 호환."""

from sqlalchemy import text

from alembic import context, op

revision = "0005_area_description"
down_revision = "0004_promotions"


def column_exists():
    return op.get_bind().execute(text(
        "SELECT COUNT(*) FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='certification_areas' AND COLUMN_NAME='description'"
    )).scalar()


def upgrade():
    if context.is_offline_mode() or not column_exists():
        op.execute("ALTER TABLE certification_areas ADD COLUMN description TEXT NULL AFTER name")


def downgrade():
    if context.is_offline_mode() or column_exists():
        op.execute("ALTER TABLE certification_areas DROP COLUMN description")
