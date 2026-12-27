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


@pytest.mark.parametrize("status", [1, 2, 4, 5, 6])
def test_unrecognized_rows_do_not_override_approved_metadata(status):
    areas = [{"area_id": 1, "name": "전문기술역량", "max_score": 270}]
    approved = {"area_id": 1, "item_id": 1, "item_name": "자격증", "status_code": 3,
                "granted_score": 40, "item_max_score": 100}
    other = dict(approved, status_code=status, item_max_score=10)
    for rows in ([other, approved], [approved, other]):
        assert calc(areas, rows, [])["totalScore"] == 40


@pytest.mark.parametrize("groups", [None, {99: {"name": "다른 그룹", "max_score": 100}}])
def test_cumulative_groups_compare_names_instead_of_yearly_ids(groups):
    areas = [{"area_id": 1, "name": "전문기술역량", "max_score": 270}]
    rows = [{"area_id": 1, "item_id": i, "item_name": "자격증", "status_code": 3,
             "granted_score": 20, "group_id": i, "group_name": "자격증 그룹"}
            for i in (1, 2)]
    assert calc(areas, rows, [], item_groups=groups)["totalScore"] == 40


def test_numeric_caps_compare_decimal_values():
    from decimal import Decimal

    areas = [{"area_id": 1, "name": "전문기술역량", "max_score": 270}]
    rows = [{"area_id": 1, "item_id": i, "item_name": "자격증", "status_code": 3,
             "granted_score": 20, "item_max_score": cap}
            for i, cap in [(1, Decimal("50.1")), (2, 50.1)]]
    assert calc(areas, rows, [])["totalScore"] == 40
