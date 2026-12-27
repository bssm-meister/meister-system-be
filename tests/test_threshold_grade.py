import pytest

from core.exceptions import AppException, ErrorCode
from services.thresholds import evaluate_grade


@pytest.mark.security
@pytest.mark.parametrize("grade", [None, 0, 4, True, "2"])
async def test_invalid_grade_is_rejected(grade):
    with pytest.raises(AppException) as exc:
        await evaluate_grade(None, 2026, grade, [], [], [])
    assert exc.value.error_code == ErrorCode.VALIDATION_ERROR


async def test_incomplete_grade_thresholds_do_not_use_defaults(monkeypatch):
    async def partial_rules(conn, year, grade):
        return [{"area_id": 1, "s_threshold_pct": 90, "a_threshold_pct": 80}]

    monkeypatch.setattr("services.thresholds.load_thresholds", partial_rules)
    areas = [{"area_id": 1, "name": "직업기초능력", "max_score": 90}]
    with pytest.raises(AppException) as exc:
        await evaluate_grade(None, 2026, 1, areas, [], [])
    assert exc.value.error_code == ErrorCode.CONFLICT
