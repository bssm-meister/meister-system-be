import pytest

from core.exceptions import AppException, ErrorCode
from services.calculator import calculate_student_certification as calc


def test_minimum_and_pass_list_both_apply():
    areas = [{"area_id": i, "name": str(i), "max_score": 100} for i in range(1, 6)]
    rows = [{"area_id": i, "item_id": i, "status_code": 3, "granted_score": 70} for i in range(1, 6)]
    policy = {"required_min_area_grade": "A", "pass_grades_json": ["S", "A", "B"]}
    assert not calc(areas, rows, [], policy=policy)["canPrintEvaluation"]
    for row in rows:
        row["granted_score"] = 80
    assert calc(areas, rows, [], policy=policy)["canPrintEvaluation"]


@pytest.mark.parametrize("raw", ["invalid", "null", "{}", "[]", [], {}, True, [""], ["C"], [None]])
def test_invalid_pass_list_is_not_replaced_with_default(raw):
    with pytest.raises(AppException) as exc:
        calc([], [], [], policy={"pass_grades_json": raw})
    assert exc.value.error_code == ErrorCode.CONFLICT


def test_conflicting_policy_and_invalid_minimum_fail_closed():
    for policy in ({"required_min_area_grade": "S", "pass_grades_json": ["B"]},
                   {"required_min_area_grade": "INVALID"}):
        with pytest.raises(AppException):
            calc([], [], [], policy=policy)


def test_null_pass_list_retains_minimum_policy_compatibility():
    areas = [{"area_id": i, "name": str(i), "max_score": 100} for i in range(1, 6)]
    rows = [{"area_id": i, "item_id": i, "status_code": 3, "granted_score": 70} for i in range(1, 6)]
    assert calc(areas, rows, [], policy={"pass_grades_json": None})["canPrintEvaluation"]
    assert not calc(areas, rows, [], policy={"required_min_area_grade": "A"})["canPrintEvaluation"]
