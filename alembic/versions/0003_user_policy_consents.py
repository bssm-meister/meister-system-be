"""사용자 약관·개인정보 동의 이력 테이블(user_policy_consents) 추가.

Revision ID: 0003_user_policy_consents
Revises: 0002_years
Create Date: 2026-12-21 07:42:00+09:00
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0003_user_policy_consents"
down_revision: str | Sequence[str] | None = "0002_years"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """약관 및 개인정보처리방침 버전별 동의 이력을 저장하는 테이블을 생성합니다."""
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS user_policy_consents
        (
          consent_id     BIGINT                   NOT NULL AUTO_INCREMENT COMMENT '동의 이력 ID',
          user_uuid      VARCHAR(36)              NOT NULL COMMENT '유저 UUID',
          policy_type    ENUM('TERMS', 'PRIVACY') NOT NULL COMMENT '문서 유형 (이용약관 / 개인정보처리방침)',
          policy_version VARCHAR(20)              NOT NULL COMMENT '동의한 문서 버전 또는 시행일',
          agreed         BOOL                     NOT NULL DEFAULT TRUE COMMENT '동의 여부',
          agreed_at      DATETIME                 NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '동의 시각',
          PRIMARY KEY (consent_id),
          UNIQUE KEY uq_user_policy_version (user_uuid, policy_type, policy_version),
          KEY idx_user_policy_consents_user (user_uuid),
          CONSTRAINT FK_users_TO_user_policy_consents
            FOREIGN KEY (user_uuid)
            REFERENCES users (uuid)
            ON DELETE CASCADE
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT '사용자 약관·개인정보 동의 이력 테이블'
        """
    )


def downgrade() -> None:
    """user_policy_consents 테이블을 제거합니다."""
    op.execute("DROP TABLE IF EXISTS user_policy_consents")
