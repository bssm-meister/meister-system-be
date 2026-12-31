"""Drop student_uid columns and unique index from students and promotion_batch_items."""

from alembic import op

revision = "0016_drop_student_uid"
down_revision = "0015_student_uid_uuid_v4"


def upgrade() -> None:
    op.execute("ALTER TABLE students DROP INDEX UQ_students_uid")
    op.execute("ALTER TABLE students DROP COLUMN student_uid")
    op.execute("ALTER TABLE promotion_batch_items DROP COLUMN student_uid")


def downgrade() -> None:
    op.execute(
        "ALTER TABLE students ADD COLUMN student_uid VARCHAR(36) NULL "
        "COMMENT '학년이 바뀌어도 변하지 않는 학생 불변 고유번호 (UUID v4)' AFTER student_id"
    )
    op.execute(
        "UPDATE students SET student_uid = COALESCE(uuid, CONCAT('restored-', student_id)) "
        "WHERE student_uid IS NULL"
    )
    op.execute(
        "ALTER TABLE students MODIFY COLUMN student_uid VARCHAR(36) NOT NULL "
        "COMMENT '학년이 바뀌어도 변하지 않는 학생 불변 고유번호 (UUID v4)'"
    )
    op.execute("ALTER TABLE students ADD CONSTRAINT UQ_students_uid UNIQUE (student_uid)")
    op.execute(
        "ALTER TABLE promotion_batch_items ADD COLUMN student_uid VARCHAR(36) NULL "
        "COMMENT '불변 학생 고유번호 (UUID v4)' AFTER student_id"
    )
    op.execute(
        "UPDATE promotion_batch_items SET student_uid = CONCAT('restored-', COALESCE(student_id, batch_item_id)) "
        "WHERE student_uid IS NULL"
    )
    op.execute(
        "ALTER TABLE promotion_batch_items MODIFY COLUMN student_uid VARCHAR(36) NOT NULL "
        "COMMENT '불변 학생 고유번호 (UUID v4)'"
    )
