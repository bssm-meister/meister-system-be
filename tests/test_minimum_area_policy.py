import pytest

from core.exceptions import AppException, ErrorCode
from services.calculator import calculate_student_certification as calc


@pytest.mark.parametrize("count", [0, 1, 4, 6, True, "5"])
def test_variable_area_policy_is_not_silently_ignored(count):
    with pytest.raises(AppException) as exc:
        calc([], [], [], policy={"min_achieved_area_count": count})
    assert exc.value.error_code == ErrorCode.CONFLICT


@pytest.mark.parametrize("count", [None, 5])
def test_complete_area_policy_accepts_all_five_only(count):
    areas = [{"area_id": i, "name": str(i), "max_score": 100} for i in range(1, 6)]
    rows = [{"area_id": i, "item_id": i, "status_code": 3, "granted_score": 70} for i in range(1, 6)]
    policy = {"min_achieved_area_count": count}
    assert calc(areas, rows, [], policy=policy)["canPrintEvaluation"]
    rows.pop()
    assert not calc(areas, rows, [], policy=policy)["canPrintEvaluation"]
