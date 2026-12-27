from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.exceptions import AppException
from schemas.years import NewYear
from services import years


async def test_empty_year_cannot_be_activated():
    cur = MagicMock()
    cur.execute = AsyncMock()
    cur.fetchall = AsyncMock(return_value=[])
    with pytest.raises(AppException):
        await years.ensure_ready(cur, 1)


async def test_create_2026_seeds_inside_transaction(monkeypatch):
    cur = MagicMock(lastrowid=7)
    cur.execute = AsyncMock()
    @asynccontextmanager
    async def transaction(*args):
        yield cur
    monkeypatch.setattr(years, "transaction", transaction)
    seed = AsyncMock()
    ready = AsyncMock()
    monkeypatch.setattr(years, "seed", seed)
    monkeypatch.setattr(years, "ensure_ready", ready)
    await years.create_year(None, SimpleNamespace(), NewYear(year=2026, status="ACTIVE"), "127.0.0.1")
    seed.assert_awaited_once_with(cur, 7)
    ready.assert_awaited_once_with(cur, 7)


@pytest.mark.parametrize("missing", [None, "policy", "threshold"])
async def test_prepared_year_requires_policy_and_every_grade(missing):
    from services.criteria_seed import OFFICIAL
    cur = MagicMock()
    cur.execute = AsyncMock()
    areas = [{"area_id": i, "name": n, "max_score": score} for i, (n, _, score) in enumerate(OFFICIAL, 1)]
    rules = [{"area_id": i, "grade": g, "s_threshold_pct": 90, "a_threshold_pct": 80, "b_threshold_pct": 70}
             for i in range(1, 6) for g in range(4)]
    if missing == "threshold":
        rules.pop()
    cur.fetchall = AsyncMock(side_effect=[areas, rules])
    cur.fetchone = AsyncMock(return_value=None if missing == "policy" else {"policy_id": 1})
    if missing:
        with pytest.raises(AppException):
            await years.ensure_ready(cur, 7)
    else:
        await years.ensure_ready(cur, 7)
