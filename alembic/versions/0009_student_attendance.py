"""Add student_attendance table for NEIS attendance imports."""

from sqlalchemy import inspect

from alembic import context, op

revision = "0009_student_attendance"
down_revision = "0008_partc_point_version"


def _has_table() -> bool:
    return inspect(op.get_bind()).has_table("student_attendance")


def upgrade() -> None:
    if context.is_offline_mode() or not _has_table():
        op.execute(
            """CREATE TABLE student_attendance (
              attendance_id INT NOT NULL AUTO_INCREMENT,
              student_id INT NOT NULL,
              year_id INT NOT NULL,
              semester TINYINT NOT NULL DEFAULT 1,
              school_days SMALLINT NOT NULL DEFAULT 0,
              absence_illness SMALLINT NOT NULL DEFAULT 0,
              absence_unexcused SMALLINT NOT NULL DEFAULT 0,
              absence_other SMALLINT NOT NULL DEFAULT 0,
              tardy_illness SMALLINT NOT NULL DEFAULT 0,
              tardy_unexcused SMALLINT NOT NULL DEFAULT 0,
              tardy_other SMALLINT NOT NULL DEFAULT 0,
              early_leave_illness SMALLINT NOT NULL DEFAULT 0,
              early_leave_unexcused SMALLINT NOT NULL DEFAULT 0,
              early_leave_other SMALLINT NOT NULL DEFAULT 0,
              result_illness SMALLINT NOT NULL DEFAULT 0,
              result_unexcused SMALLINT NOT NULL DEFAULT 0,
              result_other SMALLINT NOT NULL DEFAULT 0,
              remarks VARCHAR(500) NULL,
              uploaded_by_uuid VARCHAR(36) NULL,
              updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
              PRIMARY KEY (attendance_id),
              UNIQUE KEY uq_student_attendance_period (student_id, year_id, semester),
              KEY idx_student_attendance_year (year_id, semester),
              CONSTRAINT fk_student_attendance_student FOREIGN KEY (student_id)
                REFERENCES students(student_id) ON DELETE CASCADE,
              CONSTRAINT fk_student_attendance_year FOREIGN KEY (year_id)
                REFERENCES academic_years(year_id) ON DELETE CASCADE
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"""
        )


def downgrade() -> None:
    if context.is_offline_mode() or _has_table():
        op.execute("DROP TABLE student_attendance")
