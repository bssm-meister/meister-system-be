"""
tests/integration/conftest.py - Docker MySQL 8.0 실환경 통합 테스트 픽스처.

`RUN_INTEGRATION_TESTS=1` 환경변수가 설정된 경우에만 실제 MySQL에 연결하며,
테스트 종료 시 무조건 트랜잭션을 롤백해 DB 상태를 오염시키지 않습니다.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import AsyncGenerator
from typing import Any

import pytest_asyncio

try:
    import asyncmy
    from asyncmy.cursors import DictCursor
except (ImportError, ModuleNotFoundError):  # pragma: no cover
    asyncmy = None  # type: ignore
    DictCursor = None  # type: ignore

import pytest

from core.config import get_settings


def _integration_enabled() -> bool:
    return os.getenv("RUN_INTEGRATION_TESTS", "").strip().lower() in ("1", "true", "yes")


@pytest_asyncio.fixture
async def mysql_conn() -> AsyncGenerator[Any, None]:
    """실제 MySQL 8.0 커넥션을 생성하고 테스트 종료 시 무조건 롤백합니다."""
    if not _integration_enabled():
        pytest.skip("Set RUN_INTEGRATION_TESTS=1 to run Docker MySQL 8.0 integration tests")
    if asyncmy is None:
        pytest.skip("asyncmy 패키지가 설치되어 있지 않습니다.")

    cfg = get_settings()
    conn = await asyncmy.connect(
        host=cfg.DATABASE_HOST,
        port=cfg.DATABASE_PORT,
        user=cfg.DATABASE_USER,
        password=cfg.DATABASE_PASSWORD,
        database=cfg.DATABASE_NAME,
        charset=cfg.DATABASE_CHARSET,
        autocommit=False,
    )
    try:
        async with conn.cursor() as cur:
            await cur.execute("SET time_zone = '+09:00'")
            await cur.execute("SET SESSION sql_mode = 'STRICT_TRANS_TABLES,NO_ENGINE_SUBSTITUTION'")
        yield conn
    finally:
        with contextlib.suppress(Exception):
            await conn.rollback()
        conn.close()
