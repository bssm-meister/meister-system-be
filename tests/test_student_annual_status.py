from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from services.student_annual_status import load_annual_status


@pytest.mark.asyncio
async def test_annual_status_uses_approved_data_and_common_grade_thresholds(monkeypatch):
    from services import student_annual_status as service

    areas = [
        {"area_id": area, "name": f"영역 {area}", "ratio_pct": 20, "max_score": Decimal(180)}
        for area in range(1, 6)
    ]
    accepted = [
        {"area_id": area, "item_id": area, "status_code": 3, "granted_score": 150}
        for area in range(1, 6)
    ]
    cursor = AsyncMock()
    cursor.fetchone.side_effect = [
        {"year_id": 1, "year": 2026, "grade": 2, "class_no": 1, "number": 5},
        None,
        {"hours": Decimal("32.50")},
    ]
    cursor.fetchall.side_effect = [areas, accepted, [], [{"type": "-", "points": 2}]]
    conn = MagicMock()
    conn.cursor.return_value.__aenter__.return_value = cursor
    monkeypatch.setattr(service, "load_thresholds", AsyncMock(return_value=[
        {"area_id": area, "s_threshold_pct": 90, "a_threshold_pct": 80, "b_threshold_pct": 70}
        for area in range(1, 6)
    ]))

    status = await load_annual_status(conn, 12, 2026)

    assert status["total_score"] == 750
    assert status["can_print_evaluation"] is True
    assert status["cert_status"] == "달성"
    assert status["volunteer_hours"] == 32.5
    assert status["demerit_total"] == -2
    assert status["unmet_areas"] == []
