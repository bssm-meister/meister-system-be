from unittest.mock import AsyncMock, MagicMock

import pytest

from core.exceptions import AppException, ErrorCode
from services import thresholds


def database(status):
    conn, cur = MagicMock(), MagicMock()
    conn.autocommit, conn.commit, conn.rollback = AsyncMock(), AsyncMock(), AsyncMock()
    cur.execute = AsyncMock()
    cur.rowcount = 1
    cur.fetchone = AsyncMock(side_effect=[
        {"year_id": 1, "status": status},
        {"s_threshold_pct": 90, "a_threshold_pct": 80, "b_threshold_pct": 70},
    ])
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)
    return conn, cur


async def test_active_year_deletion_is_rejected_and_rolled_back():
    conn, cur = database("ACTIVE")
    with pytest.raises(AppException) as error:
        await thresholds.remove_threshold(conn, object(), 2026, 3, 10, None)
    assert error.value.error_code == ErrorCode.CONFLICT
    assert cur.execute.await_count == 1
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


async def test_inactive_year_deletion_keeps_audit_and_commit(monkeypatch):
    conn, cur = database("GRACE_PERIOD")
    audit = AsyncMock()
    monkeypatch.setattr(thresholds, "record_audit_log", audit)
    result = await thresholds.remove_threshold(conn, object(), 2025, 3, 10, None)
    assert result == {"year": 2025, "grade": 3, "area_id": 10}
    assert "DELETE FROM area_grade_thresholds" in cur.execute.await_args.args[0]
    audit.assert_awaited_once()
    conn.commit.assert_awaited_once()


async def test_active_year_threshold_save_lock_remains_available():
    _, cur = database("ACTIVE")
    assert await thresholds.lock_year(cur, 2026) == 1
