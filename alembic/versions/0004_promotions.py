"""Persist administrator-bound promotion reviews between requests."""

import sqlalchemy as sa

from alembic import context, op

revision = "0004_promotions"
down_revision = "0003_partc_criteria_imports"
branch_labels = None
depends_on = None


def upgrade():
    if not context.is_offline_mode():
        columns = sa.inspect(op.get_bind()).get_columns("promotion_batches")
        if "roster_hash" in {col["name"] for col in columns}:
            return
    op.execute("""ALTER TABLE promotion_batches
            ADD COLUMN roster_hash BINARY(32) NULL UNIQUE,
            ADD COLUMN source_hash BINARY(32) NULL,
            ADD COLUMN previewed_at DATETIME NULL,
            ADD COLUMN teacher_mappings JSON NULL""")


def downgrade():
    op.execute("""ALTER TABLE promotion_batches DROP COLUMN roster_hash,
        DROP COLUMN source_hash, DROP COLUMN previewed_at, DROP COLUMN teacher_mappings""")
