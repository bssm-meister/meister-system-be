from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from schemas.common import KST
from services import student_cumulative_status as service


@pytest.mark.security
async def test_retention_uses_kst_date_instead_of_database_timezone(monkeypatch):
    class FrozenDatetime:
        @classmethod
        def now(cls, tz):
            assert tz == KST
            return datetime(2026, 12, 28, 1, 0, tzinfo=tz)

    conn, cur = MagicMock(), MagicMock()
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)
    cur.execute = AsyncMock()
    cur.fetchall = AsyncMock(return_value=[{"year": 2026, "year_id": 1}])
    monkeypatch.setattr(service, "datetime", FrozenDatetime)
    result = await service.cumulative_record(conn, 7, through_year=2026)
    sql, params = cur.execute.await_args.args
    assert result[0]["year_id"] == 1
    assert "CURDATE()" not in sql and "retention_until >= %s" in sql
    assert params == (7, datetime(2026, 12, 28).date(), 2026, 2026)
    assert sql.count("%s") == len(params)
