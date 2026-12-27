from unittest.mock import AsyncMock, MagicMock

from services import teacher_dashboard as service


async def test_metrics_keep_volunteer_counts_separate_and_use_configured_alert_threshold(monkeypatch):
    conn, cur = MagicMock(), AsyncMock()
    conn.cursor.return_value.__aenter__.return_value = cur
    cur.fetchall.return_value = [
        {"student_id": 1, "pending_submissions_count": 1, "appeals_count": 0,
         "pending_volunteer_plans_count": 2, "pending_volunteer_records_count": 3},
        {"student_id": 2, "pending_submissions_count": 0, "appeals_count": 1,
         "pending_volunteer_plans_count": 0, "pending_volunteer_records_count": 1},
    ]
    cur.fetchone.return_value = {"points": 10}
    prefetch = AsyncMock(return_value=[
        {"student_id": 1, "cert_status": "달성", "net_point_total": -10},
        {"student_id": 2, "cert_status": "미달성", "net_point_total": -9},
    ])
    monkeypatch.setattr(service, "cohort", prefetch)
    result = await service.dashboard_metrics(conn, {"year": 2026, "year_id": 1}, {"grade": 2, "class_no": 1})
    assert result["pending_volunteer_plans_count"] == 2
    assert result["pending_volunteer_records_count"] == 4
    assert result["threshold_alert_students_count"] == 1
    assert result["class_achievement_rate"] == 50
    prefetch.assert_awaited_once()
