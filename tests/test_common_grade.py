import pytest

from services.calculator import calculate_student_certification


@pytest.mark.parametrize("grade", [1, 2, 3])
def test_common_and_specific_items(grade):
    area = {"area_id": 1, "name": "직업기초능력", "max_score": 90}
    rows = [
        {"area_id": 1, "item_id": i, "target_grade": target, "status_code": 3, "granted_score": score}
        for i, (target, score) in enumerate([(0, 30), (None, 10), (grade, 20), (grade % 3 + 1, 15)], 1)
    ]
    cuts = {1: {"s_threshold_pct": 90, "a_threshold_pct": 80, "b_threshold_pct": 70}}
    result = calculate_student_certification([area], rows, [], student_grade=grade, thresholds_by_area=cuts)
    assert result["totalScore"] == 60
