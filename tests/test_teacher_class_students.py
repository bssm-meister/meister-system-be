from unittest.mock import AsyncMock, MagicMock

from services import teacher_class_students as service


async def test_filter_applies_before_pagination(monkeypatch):
    conn, cur = MagicMock(), AsyncMock()
    conn.cursor.return_value.__aenter__.return_value = cur
    cur.fetchall.return_value = [{"student_id": i} for i in (1, 2, 3)]
    annual = {"total_score": 100, "pending_count": 0, "net_point_total": 0, "volunteer_hours": 0}
    prefetch = AsyncMock(return_value=[
        {**annual, "student_id": 1, "cert_status": "미달성"},
        {**annual, "student_id": 2, "cert_status": "달성"},
        {**annual, "student_id": 3, "cert_status": "달성"},
    ])
    monkeypatch.setattr(service, "cohort", prefetch)
    rows, metadata = await service.list_class_students(
        conn, {"year": 2026, "year_id": 1}, {"grade": 2, "class_no": 1}, "달성", None, 2, 1,
    )
    assert [row["student_id"] for row in rows] == [3]
    assert metadata.total_elements == 2
    prefetch.assert_awaited_once()


async def test_sort_by_score_sorts_before_pagination(monkeypatch):
    conn, cur = MagicMock(), AsyncMock()
    conn.cursor.return_value.__aenter__.return_value = cur
    cur.fetchall.return_value = [
        {"student_id": 1, "grade": 2, "class_no": 1, "number": 1},
        {"student_id": 2, "grade": 2, "class_no": 1, "number": 2},
        {"student_id": 3, "grade": 2, "class_no": 1, "number": 3},
    ]
    annual = {"cert_status": "달성", "pending_count": 0, "net_point_total": 0, "volunteer_hours": 0}
    prefetch = AsyncMock(return_value=[
        {**annual, "student_id": 1, "total_score": 150.0},
        {**annual, "student_id": 2, "total_score": 320.0},
        {**annual, "student_id": 3, "total_score": 210.0},
    ])
    monkeypatch.setattr(service, "cohort", prefetch)
    rows, metadata = await service.list_class_students(
        conn, {"year": 2026, "year_id": 1}, {"grade": 2, "class_no": 1}, None, None, 1, 2, sort_by="score_desc",
    )
    assert [row["student_id"] for row in rows] == [2, 3]
    assert metadata.total_elements == 3
