"""baseline v2 schema (be/databases_v2.sql 35 tables)

Revision ID: 0001_baseline_v2
Revises:
Create Date: 2026-12-04 13:30:00+09:00

Usage:
- 이미 `be/databases_v2.sql`로 초기화된 DB는 `alembic stamp 0001_baseline_v2`로 기준선을 마킹합니다.
- 이후 모든 스키마 변경은 `alembic revision -m "<설명>"`으로 새 리비전을 생성하고
  `upgrade()` / `downgrade()`에 `op.execute(...)`를 작성합니다.
"""

from __future__ import annotations

from typing import Sequence, Union

revision: str = "0001_baseline_v2"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Baseline schema is initialized by be/databases_v2.sql."""
    pass


def downgrade() -> None:
    """Baseline cannot be downgraded automatically."""
    pass
