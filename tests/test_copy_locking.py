import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from asyncmy.errors import InterfaceError

from services.calculator import copy_criteria_from_year


@pytest.mark.security
@pytest.mark.parametrize("source,target", [(2025, 2026), (2026, 2025)])
async def test_lock_order_and_cancelled_copy_rolls_back(source, target):
    conn = MagicMock()
    conn.autocommit, conn.commit, conn.rollback = AsyncMock(), AsyncMock(), AsyncMock()
    cur = MagicMock()
    cur.execute = AsyncMock(side_effect=[None, None, asyncio.CancelledError()])
    cur.fetchone = AsyncMock(
        side_effect=[{"year_id": 1, "status": "GRACE_PERIOD"}, {"year_id": 2, "status": "GRACE_PERIOD"}]
    )
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)
    with pytest.raises(asyncio.CancelledError):
        await copy_criteria_from_year(conn, source, target)
    calls = cur.execute.await_args_list
    assert [calls[0].args[1][0], calls[1].args[1][0]] == sorted([source, target])
    for call in calls[:2]:
        assert ("FOR SHARE" if call.args[1][0] == source else "FOR UPDATE") in call.args[0]
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()
    conn.autocommit.assert_awaited_with(True)


@pytest.mark.security
async def test_copy_without_actor_still_audits_and_audit_failure_rolls_back(monkeypatch):
    conn = MagicMock()
    conn.autocommit, conn.commit, conn.rollback = AsyncMock(), AsyncMock(), AsyncMock()
    cur = MagicMock(lastrowid=7)
    cur.execute = AsyncMock()
    cur.fetchone = AsyncMock(
        side_effect=[{"year_id": 1, "status": "CLOSED"}, {"year_id": 2, "status": "GRACE_PERIOD"}, None, None, None]
    )
    cur.fetchall = AsyncMock(
        side_effect=[
            [{"area_id": 1, "grade": 0, "name": "영역", "ratio_pct": 100, "max_score": 100, "display_order": 1}],
            [],
            [],
            [],
        ]
    )
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)
    audit = AsyncMock(side_effect=RuntimeError("audit failure"))
    monkeypatch.setattr("services.calculator.record_audit_log", audit)
    with pytest.raises(RuntimeError):
        await copy_criteria_from_year(conn, 2025, 2026)
    assert audit.await_args.kwargs["actor"] is None
    assert audit.await_args.kwargs["target_id"] == 2026
    assert audit.await_args.kwargs["details"] == {"source_year": 2025, "target_year": 2026}
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


@pytest.mark.security
async def test_cancel_preserved_when_driver_has_already_closed_connection():
    conn = MagicMock()
    conn.autocommit = AsyncMock()
    conn.rollback = AsyncMock(side_effect=InterfaceError("Cancelled during execution"))
    cur = MagicMock()
    cur.execute = AsyncMock(side_effect=asyncio.CancelledError())
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)
    with pytest.raises(asyncio.CancelledError):
        await copy_criteria_from_year(conn, 2025, 2026)
    conn.close.assert_called_once()
