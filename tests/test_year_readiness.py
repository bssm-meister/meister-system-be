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


async def test_raw_score_thresholds_with_tied_truncated_pct_pass_readiness():
    from decimal import Decimal

    from services.criteria_seed import OFFICIAL

    cur = MagicMock()
    cur.execute = AsyncMock()
    areas = [{"area_id": i, "name": n, "max_score": Decimal(score)} for i, (n, _, score) in enumerate(OFFICIAL, 1)]
    rules = [
        {
            "area_id": a["area_id"],
            "grade": g,
            "s_threshold_pct": Decimal("74.08"),
            "a_threshold_pct": Decimal("74.07"),
            "b_threshold_pct": Decimal("74.07"),
            "s_min_score": Decimal("200.02") if a["max_score"] >= Decimal(270) else a["max_score"] * Decimal("0.9"),
            "a_min_score": Decimal("200.01") if a["max_score"] >= Decimal(270) else a["max_score"] * Decimal("0.8"),
            "b_min_score": Decimal("200.00") if a["max_score"] >= Decimal(270) else a["max_score"] * Decimal("0.7"),
        }
        for a in areas
        for g in range(4)
    ]
    cur.fetchall = AsyncMock(side_effect=[areas, rules])
    cur.fetchone = AsyncMock(return_value={"policy_id": 1})
    await years.ensure_ready(cur, 7)


@pytest.mark.parametrize(
    ("s_raw", "a_raw", "b_raw"),
    [
        ("200.00", "200.01", "200.02"),
        ("9999.00", "200.01", "200.00"),
        ("200.01", "200.01", "200.00"),
    ],
)
async def test_invalid_raw_score_thresholds_fail_readiness(s_raw, a_raw, b_raw):
    from decimal import Decimal

    from services.criteria_seed import OFFICIAL

    cur = MagicMock()
    cur.execute = AsyncMock()
    areas = [{"area_id": i, "name": n, "max_score": Decimal(score)} for i, (n, _, score) in enumerate(OFFICIAL, 1)]
    rules = [
        {
            "area_id": i,
            "grade": g,
            "s_threshold_pct": Decimal("90.00"),
            "a_threshold_pct": Decimal("80.00"),
            "b_threshold_pct": Decimal("70.00"),
            "s_min_score": Decimal(s_raw),
            "a_min_score": Decimal(a_raw),
            "b_min_score": Decimal(b_raw),
        }
        for i in range(1, 6)
        for g in range(4)
    ]
    cur.fetchall = AsyncMock(side_effect=[areas, rules])
    cur.fetchone = AsyncMock(return_value={"policy_id": 1})
    with pytest.raises(AppException):
        await years.ensure_ready(cur, 7)


@pytest.mark.asyncio
async def test_ensure_ready_accepts_400_point_operating_plan():
    from decimal import Decimal

    cur = AsyncMock()
    cur.execute = AsyncMock()
    areas = [
        {"area_id": 1, "name": "직업기초능력", "max_score": Decimal("40.00")},
        {"area_id": 2, "name": "전문기술역량", "max_score": Decimal("120.00")},
        {"area_id": 3, "name": "인성/직업의식", "max_score": Decimal("80.00")},
        {"area_id": 4, "name": "인문학적소양", "max_score": Decimal("80.00")},
        {"area_id": 5, "name": "외국어능력", "max_score": Decimal("80.00")},
    ]
    rules = [
        {
            "area_id": i,
            "grade": g,
            "s_threshold_pct": Decimal("90.00"),
            "a_threshold_pct": Decimal("80.00"),
            "b_threshold_pct": Decimal("70.00"),
            "s_min_score": None,
            "a_min_score": None,
            "b_min_score": None,
        }
        for i in range(1, 6)
        for g in range(4)
    ]
    cur.fetchall = AsyncMock(side_effect=[areas, rules])
    cur.fetchone = AsyncMock(return_value={"policy_id": 1})
    await years.ensure_ready(cur, 7)
