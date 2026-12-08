"""
core/database.py - asyncmy MySQL 8.0 커넥션 풀 및 Fail-Closed Redis 풀 관리 모듈.
"""

from __future__ import annotations

import logging
from typing import Any, AsyncGenerator, Optional
from urllib.parse import urlparse

try:
    import asyncmy
    from asyncmy.cursors import DictCursor
except (ImportError, ModuleNotFoundError):  # pragma: no cover
    asyncmy = None  # type: ignore
    DictCursor = None  # type: ignore

import redis.asyncio as aioredis

from core.circuit_breaker import StrictRedisWrapper, redis_circuit_breaker
from core.config import get_settings
from core.exceptions import AppException, ErrorCode, RedisUnavailableError

logger = logging.getLogger("meister.database")

pool: Optional[Any] = None
redis_pool: Optional[aioredis.ConnectionPool] = None
redis_client: Optional[aioredis.Redis] = None


async def init_db_pool() -> Any:
    """MySQL 8.0 asyncmy 비동기 커넥션 풀을 초기화합니다."""
    global pool
    if asyncmy is None:
        raise RuntimeError("asyncmy 패키지가 설치되어 있지 않습니다.")

    cfg = get_settings()
    cfg.validate_production_secrets()

    pool = await asyncmy.create_pool(
        host=cfg.DATABASE_HOST,
        port=cfg.DATABASE_PORT,
        user=cfg.DATABASE_USER,
        password=cfg.DATABASE_PASSWORD,
        database=cfg.DATABASE_NAME,
        charset=cfg.DATABASE_CHARSET,
        autocommit=True,
        minsize=cfg.DATABASE_POOL_MIN,
        maxsize=cfg.DATABASE_POOL_MAX,
        pool_recycle=1800,
        init_command="SET SESSION transaction_isolation = 'READ-COMMITTED', time_zone = '+00:00'",
    )
    return pool


async def close_db_pool() -> None:
    """MySQL 커넥션 풀을 안전하게 종료합니다."""
    global pool
    if pool is not None:
        pool.close()
        await pool.wait_closed()
        pool = None


async def init_redis_pool() -> aioredis.Redis:
    """Redis 7 비동기 커넥션 풀을 초기화합니다."""
    global redis_pool, redis_client
    cfg = get_settings()
    cfg.validate_production_secrets()

    pool_kwargs: dict[str, Any] = {
        "decode_responses": True,
        "max_connections": cfg.REDIS_POOL_MAX,
        "socket_timeout": cfg.REDIS_SOCKET_TIMEOUT,
        "socket_connect_timeout": cfg.REDIS_SOCKET_CONNECT_TIMEOUT,
    }
    parsed_url = urlparse(cfg.REDIS_URL)
    if not parsed_url.password and cfg.REDIS_PASSWORD:
        pool_kwargs["password"] = cfg.REDIS_PASSWORD

    redis_pool = aioredis.ConnectionPool.from_url(cfg.REDIS_URL, **pool_kwargs)
    redis_client = aioredis.Redis(connection_pool=redis_pool)
    return redis_client


async def close_redis_pool() -> None:
    """Redis 커넥션 풀을 안전하게 종료합니다."""
    global redis_pool, redis_client
    if redis_client is not None:
        await redis_client.aclose()
        redis_client = None
    if redis_pool is not None:
        await redis_pool.disconnect()
        redis_pool = None


async def init_pools() -> None:
    """DB 및 Redis 풀을 일괄 초기화합니다."""
    await init_db_pool()
    await init_redis_pool()


async def close_pools() -> None:
    """DB 및 Redis 풀을 일괄 종료합니다."""
    await close_db_pool()
    await close_redis_pool()


async def get_db() -> AsyncGenerator[Any, None]:
    """요청 단위 MySQL 커넥션 의존성 (종료 시 미완료 트랜잭션 롤백 및 autocommit 복구)."""
    if pool is None:
        try:
            await init_db_pool()
        except Exception as exc:
            logger.error("DB 커넥션 풀 획득 실패: %s", type(exc).__name__)
            raise AppException(ErrorCode.SERVICE_UNAVAILABLE, "데이터베이스 연결을 사용할 수 없습니다.") from exc

    async with pool.acquire() as conn:
        try:
            yield conn
        finally:
            get_ac = getattr(conn, "get_autocommit", None)
            needs_reset = (not callable(get_ac)) or (not bool(get_ac()))
            if needs_reset:
                try:
                    await conn.rollback()
                except Exception:
                    pass
                try:
                    await conn.autocommit(True)
                except Exception:
                    pass


async def get_redis() -> AsyncGenerator[StrictRedisWrapper, None]:
    """요청 단위 Fail-Closed StrictRedisWrapper 의존성."""
    global redis_client
    if redis_client is None:
        try:
            await init_redis_pool()
        except Exception as exc:
            logger.error("Redis 커넥션 풀 초기화 실패: %s", type(exc).__name__)
            raise RedisUnavailableError("Redis 연결을 초기화할 수 없습니다.") from exc

    yield StrictRedisWrapper(
        redis_client,
        breaker=redis_circuit_breaker,
        timeout_seconds=get_settings().REDIS_SOCKET_TIMEOUT,
    )
