"""Widen student_uid columns from VARCHAR(30) to VARCHAR(36) for standard UUID v4 values."""

from alembic import op

revision = "0015_student_uid_uuid_v4"
down_revision = "0014_cohort_scoring_policies"


def upgrade() -> None:
    op.execute(
        "ALTER TABLE students MODIFY COLUMN student_uid VARCHAR(36) NOT NULL "
        "COMMENT '학년이 바뀌어도 변하지 않는 학생 불변 고유번호 (UUID v4)'"
    )
    op.execute(
        "ALTER TABLE promotion_batch_items MODIFY COLUMN student_uid VARCHAR(36) NOT NULL "
        "COMMENT '불변 학생 고유번호 (UUID v4)'"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE promotion_batch_items MODIFY COLUMN student_uid VARCHAR(30) NOT NULL "
        "COMMENT '불변 학생 고유번호'"
    )
    op.execute(
        "ALTER TABLE students MODIFY COLUMN student_uid VARCHAR(30) NOT NULL "
        "COMMENT '학년이 바뀌어도 변하지 않는 학생 불변 고유번호'"
    )
