from unittest.mock import AsyncMock, MagicMock

from services.teacher_monthly_evaluation import monthly_evaluations


async def test_monthly_status_counts_zero_score_and_pending():
    conn, cur = MagicMock(), AsyncMock()
    conn.cursor.return_value.__aenter__.return_value = cur
    students = [
        {"student_id": 1, "name": "가", "class_no": 1, "number": 1},
        {"student_id": 2, "name": "나", "class_no": 1, "number": 2},
        {"student_id": 3, "name": "다", "class_no": 1, "number": 3},
    ]
    areas = [{"area_id": 1, "name": "영역", "max_score": 100}]
    rows = [
        {"student_id": 1, "status_code": 3, "granted_score": 0, "area_id": 1, "item_id": 1},
        {"student_id": 2, "status_code": 3, "granted_score": 5, "area_id": 1, "item_id": 1},
        {"student_id": 2, "status_code": 1, "granted_score": None, "area_id": 1, "item_id": 1},
    ]
    cur.fetchall.side_effect = [students, areas, [], rows]
    cur.fetchone.return_value = {"is_closed": True}
    result = await monthly_evaluations(conn, {"year_id": 1, "year": 2026}, 4, 1)
    assert result["is_closed"] is True
    assert (result["evaluated_count"], result["pending_count"]) == (1, 2)
    assert [item["evaluation_status"] for item in result["items"]] == ["COMPLETED", "PENDING", "PENDING"]
    assert result["items"][0]["score"] == 0
    assert cur.execute.await_args_list[-1].args[1] == (1, 1, 4, 1, 1)
