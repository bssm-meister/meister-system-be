"""Docker MySQL 8.0 스키마 및 제약조건 스모크 통합 테스트."""

from __future__ import annotations

from typing import Any

import pytest

from core.config import get_settings

try:
    from asyncmy.cursors import DictCursor
except (ImportError, ModuleNotFoundError):  # pragma: no cover
    DictCursor = None  # type: ignore


@pytest.mark.integration
@pytest.mark.asyncio
async def test_mysql_schema_baseline_and_delegated_permissions(mysql_conn: Any) -> None:
    """실제 MySQL 8.0에서 STRICT_TRANS_TABLES, 35테이블 기준선, DEMERIT_ALERT_RECEIVER ENUM을 검증합니다."""
    cfg = get_settings()
    cursor_kwargs = {"cursor": DictCursor} if DictCursor is not None else {}

    async with mysql_conn.cursor(**cursor_kwargs) as cur:
        await cur.execute("SELECT @@sql_mode AS sql_mode")
        mode_row = await cur.fetchone()
        assert mode_row is not None
        assert "STRICT_TRANS_TABLES" in str(mode_row["sql_mode"])

        await cur.execute(
            """
            SELECT COUNT(*) AS table_count
            FROM information_schema.tables
            WHERE table_schema = %s AND table_type = 'BASE TABLE'
            """,
            (cfg.DATABASE_NAME,),
        )
        cnt_row = await cur.fetchone()
        assert cnt_row is not None
        assert int(cnt_row["table_count"]) >= 35

        await cur.execute(
            """
            SELECT COLUMN_TYPE AS col_type
            FROM information_schema.columns
            WHERE table_schema = %s
              AND table_name = 'teacher_delegated_permissions'
              AND column_name = 'permission_code'
            LIMIT 1
            """,
            (cfg.DATABASE_NAME,),
        )
        col_row = await cur.fetchone()
        assert col_row is not None
        assert "DEMERIT_ALERT_RECEIVER" in str(col_row["col_type"])
