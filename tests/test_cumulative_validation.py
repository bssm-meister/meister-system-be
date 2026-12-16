import pytest

from core.exceptions import AppException, ErrorCode
from services.calculator import calculate_cumulative_certification as calc


def test_conflicting_caps_reject_both_orders():
    areas = [{"area_id": 1, "name": "전문기술역량", "max_score": 270}]
    rows = [{"area_id": 1, "item_id": i, "item_name": "자격증", "activity_year_id": i,
             "status_code": 3, "granted_score": 40, "item_max_score": cap}
            for i, cap in [(1, 50), (2, 100)]]
    for items in (rows, rows[::-1]):
        with pytest.raises(AppException) as exc:
            calc(areas, items, [])
        assert exc.value.error_code == ErrorCode.CONFLICT
    rows[0]["item_max_score"] = 100
    assert calc(areas, rows, [])["totalScore"] == 80


def test_unmapped_approved_area_rejects():
    with pytest.raises(AppException):
        calc([{"area_id": 1, "name": "새 이름", "max_score": 90}],
             [{"area_id": 2, "area_name": "과거 이름", "item_id": 1, "status_code": 3}], [])


def test_duplicate_names_and_strict_grade_zero():
    areas = [{"area_id": i, "name": "같은 영역", "max_score": 100} for i in range(1, 6)]
    rows = [{"area_id": i, "item_id": i, "status_code": 3, "granted_score": 90} for i in range(1, 6)]
    assert not calc(areas, rows, [])["canPrintEvaluation"]
    cuts = {(i, 1): {"s_threshold_pct": 90, "a_threshold_pct": 80, "b_threshold_pct": 70}
            for i in range(1, 6)}
    with pytest.raises(AppException):
        calc(areas, rows, [], thresholds_by_area=cuts, strict_thresholds=True)
    cuts = {(i, 0): value for (i, _), value in cuts.items()}
    assert calc(areas, rows, [], thresholds_by_area=cuts, strict_thresholds=True)["totalScore"] == 450
