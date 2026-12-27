from unittest.mock import AsyncMock, MagicMock

from services import student_cumulative_status as service


async def test_cumulative_status_uses_scoped_history_and_shared_calculator(monkeypatch):
    records = [
        {"year_id": 3, "year": 2026, "grade": 3, "class_no": 1, "number": 5, "name": "학생"},
        {"year_id": 1, "year": 2024, "grade": 1},
    ]
    areas = [{"area_id": i, "name": str(i), "max_score": 180} for i in range(1, 6)]
    cursor, conn = AsyncMock(), MagicMock()
    conn.cursor.return_value.__aenter__.return_value = cursor
    cursor.fetchall.side_effect = [areas, [], [], [], []]
    cursor.fetchone.return_value = None
    monkeypatch.setattr(service, "load_thresholds", AsyncMock(return_value=[
        {"area_id": i, "grade": 0, "s_threshold_pct": 90, "a_threshold_pct": 80, "b_threshold_pct": 70}
        for i in range(1, 6)
    ]))
    monkeypatch.setattr(service, "load_annual_status", AsyncMock(return_value={
        "total_score": 0, "cert_status": "미달성",
    }))
    result = await service.load_cumulative_status(conn, 12, records)
    assert result["student_number"] == 3105
    assert [row["year"] for row in result["yearly_summary"]] == [2024, 2026]
    assert result["graduation_cert_eligible"] is False
    assert result["volunteer_requirement"]["required_hours"] == 85.0
    assert cursor.execute.await_args_list[1].args[1] == (12, 3, 1, 1)
