from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from schemas.thresholds import ThresholdBatch
from services.thresholds import threshold_views


async def test_grade_zero_and_absolute_lower_bound():
    cur = MagicMock()
    cur.execute = AsyncMock()
    cur.fetchall = AsyncMock(return_value=[{
        "area_id": 1, "area_name": "직업기초능력", "grade": 0, "s_threshold_pct": 90, "a_threshold_pct": 80,
        "b_threshold_pct": 70, "s_min_score": Decimal("85.5"),
        "a_min_score": None, "b_min_score": None}])
    conn = MagicMock()
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    rows = await threshold_views(conn, 2026, 0)
    assert rows[0].model_dump(mode="json")["s_min_score"] == 85.5
    body = ThresholdBatch(year=2026, grade=0, thresholds=[
        {"area_id": 1, "area_name": "직업기초능력", "grade": 0, "s_threshold_pct": 90, "a_threshold_pct": 80, "b_threshold_pct": 70}])
    assert (1, 0) in body.grouped()
    with pytest.raises(ValidationError):
        ThresholdBatch(year=2026, thresholds=[{**body.thresholds[0].model_dump(), "s_min_score": 85}])
