"""MySQL에서 저장된 급간이 인증 판정에 반영되는지 검증한다."""

import pytest

from core.exceptions import AppException, ErrorCode
from services.thresholds import evaluate_grade


@pytest.mark.integration
async def test_database_threshold_changes_grade_and_missing_is_rejected(mysql_conn):
    async with mysql_conn.cursor() as cur:
        await cur.execute("SELECT COALESCE(MAX(year), 2000) + 1 FROM academic_years")
        year = (await cur.fetchone())[0]
        await cur.execute("INSERT INTO academic_years (year, status) VALUES (%s, 'GRACE_PERIOD')", (year,))
        year_id = cur.lastrowid
        await cur.execute(
            "INSERT INTO certification_areas (year_id, name, max_score) VALUES (%s, %s, %s)",
            (year_id, "테스트 영역", 100),
        )
        area_id = cur.lastrowid
        await cur.execute(
            """INSERT INTO area_grade_thresholds
            (year_id, area_id, grade, s_threshold_pct, a_threshold_pct, b_threshold_pct)
            VALUES (%s, %s, 2, 90, 80, 70)""",
            (year_id, area_id),
        )
        areas = [{"area_id": area_id, "name": "테스트 영역", "max_score": 100}]
        submissions = [{"area_id": area_id, "item_id": 1, "status_code": 3, "granted_score": 82}]

        result = await evaluate_grade(mysql_conn, year, 2, areas, submissions, [])
        assert result["areas"][0]["grade"] == "A"

        await cur.execute(
            "UPDATE area_grade_thresholds SET a_threshold_pct = 85 WHERE year_id = %s AND area_id = %s",
            (year_id, area_id),
        )
        result = await evaluate_grade(mysql_conn, year, 2, areas, submissions, [])
        assert result["areas"][0]["grade"] == "B"

        await cur.execute("DELETE FROM area_grade_thresholds WHERE year_id = %s AND area_id = %s", (year_id, area_id))
        with pytest.raises(AppException) as exc:
            await evaluate_grade(mysql_conn, year, 2, areas, submissions, [])
        assert exc.value.error_code == ErrorCode.CONFLICT
