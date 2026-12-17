"""파일 I/O 동안 커넥션을 반환하기 위한 동결 get_db 수명 어댑터."""

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, aclosing, asynccontextmanager
from dataclasses import dataclass
from typing import Any

from core.database import get_db, safe_close_connection

PlanDatabase = Callable[[], AbstractAsyncContextManager[Any]]


def get_plan_database() -> PlanDatabase:
    return plan_database


@asynccontextmanager
async def plan_database():
    async with aclosing(get_db()) as stream:
        yield await anext(stream)


@dataclass
class PlanTransactionOutcome:
    # COMMIT 시작 후에는 확인 응답 유무와 관계없이 파괴적 보상을 하지 않습니다.
    rollback_confirmed: bool = False


@asynccontextmanager
async def plan_transaction(conn: Any, outcome: PlanTransactionOutcome | None = None):
    try:
        await conn.autocommit(False)
    except BaseException:
        safe_close_connection(conn)
        raise
    commit_started = False
    failed = False
    try:
        yield
        commit_started = True
        await conn.commit()
    except BaseException:
        failed = True
        try:
            await conn.rollback()
            if outcome is not None and not commit_started:
                outcome.rollback_confirmed = True
        except BaseException:  # noqa: BLE001 -- 정리 예외가 원본 예외/취소를 덮어쓰면 안 됩니다.
            safe_close_connection(conn)
        raise
    finally:
        try:
            await conn.autocommit(True)
        except BaseException:
            safe_close_connection(conn)
            if not failed:
                raise
