"""certification_policies.required_min_area_grade 기본값을 A에서 B로 통일.

Revision ID: 0002_cert_policy_default_b
Revises: 0001_baseline_v2
Create Date: 2026-12-15 14:20:00+09:00
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0002_cert_policy_default_b"
down_revision: str | Sequence[str] | None = "0001_baseline_v2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """인증 정책 최소 요구 등급 기본값을 V2 계약/시드와 동일하게 'B'로 변경합니다."""
    op.execute(
        "ALTER TABLE certification_policies "
        "MODIFY COLUMN required_min_area_grade VARCHAR(10) NOT NULL DEFAULT 'B' "
        "COMMENT '전 영역 최소 요구 등급 (예: B, A)'"
    )


def downgrade() -> None:
    """기본값을 이전 'A'로 되돌립니다."""
    op.execute(
        "ALTER TABLE certification_policies "
        "MODIFY COLUMN required_min_area_grade VARCHAR(10) NOT NULL DEFAULT 'A' "
        "COMMENT '전 영역 최소 요구 등급 (예: A, B)'"
    )
