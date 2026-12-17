from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.exceptions import AppException, ErrorCode
from schemas.years import ChangeYear, NewYear
from services import years


async def test_closed_creation_records_archived_state(monkeypatch):
    conn = MagicMock()
    conn.autocommit, conn.commit, conn.rollback = AsyncMock(), AsyncMock(), AsyncMock()
    cur = MagicMock()
    cur.execute = AsyncMock()
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    monkeypatch.setattr(years, "record_audit_log", AsyncMock())
    await years.create_year(conn, SimpleNamespace(uuid="admin"), NewYear(year=2026, status="CLOSED"), "127.0.0.1")
    assert cur.execute.await_args.args[1] == (2026, "CLOSED", False, "CLOSED")
    conn.commit.assert_awaited_once()


@pytest.mark.parametrize("status", ["ACTIVE", "GRACE_PERIOD", "CLOSED"])
async def test_closed_year_cannot_be_reopened(monkeypatch, status):
    conn = MagicMock()
    conn.autocommit, conn.commit, conn.rollback = AsyncMock(), AsyncMock(), AsyncMock()
    cur = MagicMock()
    cur.execute = AsyncMock()
    cur.fetchone = AsyncMock(return_value={"year_id": 1, "status": "CLOSED", "is_activated": False})
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    monkeypatch.setattr(years, "record_audit_log", AsyncMock())
    with pytest.raises(AppException) as exc:
        await years.change_year(conn, SimpleNamespace(uuid="admin"), 2026, ChangeYear(status=status), "127.0.0.1")
    assert exc.value.error_code == ErrorCode.INACTIVE_YEAR
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()
