"""통합 감사 Part C 재현: 풀 획득 전 JWT, 요청 내 Actor, 연도별 인가, 정리 실패."""

import asyncio

import pytest
from test_volunteer_records import client as record_client
from test_volunteer_records import plan_conn as record_conn

from core.exceptions import AppException, ErrorCode
from services.volunteer_db import PlanTransactionOutcome, plan_transaction

client = record_client
plan_conn = record_conn
pytestmark = pytest.mark.security


class BrokenConnection:
    def __init__(self, failures):
        self.failures = set(failures)
        self.closed = 0
        self.events = []

    async def autocommit(self, enabled):
        phase = "restore" if enabled else "begin"
        self.events.append(phase)
        if phase in self.failures:
            raise OSError(phase)

    async def rollback(self):
        self.events.append("rollback")
        if "rollback" in self.failures:
            raise OSError("rollback")

    async def commit(self):
        self.events.append("commit")
        if "commit" in self.failures:
            raise OSError("commit")

    def close(self):
        self.closed += 1


@pytest.mark.parametrize("failures", [{"rollback"}, {"restore"}, {"rollback", "restore"}])
@pytest.mark.parametrize("cancel", [False, True])
async def test_cleanup_closes_connection_without_masking_original(failures, cancel):
    conn = BrokenConnection(failures)
    original = asyncio.CancelledError() if cancel else AppException(ErrorCode.FORBIDDEN)
    outcome = PlanTransactionOutcome()
    with pytest.raises(type(original)) as caught:
        async with plan_transaction(conn, outcome):
            raise original
    assert caught.value is original
    assert conn.closed >= 1
    assert outcome.rollback_confirmed == ("rollback" not in failures)


@pytest.mark.parametrize("phase", ["begin", "restore"])
async def test_cleanup_only_failure_is_reported_and_connection_discarded(phase):
    conn = BrokenConnection({phase})
    with pytest.raises(OSError, match=phase):
        async with plan_transaction(conn):
            pass
    assert conn.closed == 1


async def test_commit_error_stays_uncertain_when_rollback_and_restore_fail():
    conn = BrokenConnection({"commit", "rollback", "restore"})
    outcome = PlanTransactionOutcome()
    with pytest.raises(OSError, match="commit"):
        async with plan_transaction(conn, outcome):
            pass
    assert conn.closed >= 1 and not outcome.rollback_confirmed
