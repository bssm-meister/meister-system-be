import pytest

from services.calculator import calculate_cumulative_certification


@pytest.mark.parametrize("approved, expected", [(None, 84), (0, 84), (1, 85)])
def test_only_approved_hours_count_towards_graduation(approved, expected):
    records = [{"status": "APPROVED", "approved_hours": 2} for _ in range(42)]
    records.append({"status": "APPROVED", "applied_hours": 2, "approved_hours": approved})
    records.append({"status": "APPROVED", "applied_hours": 1})
    result = calculate_cumulative_certification([], [], [], records)
    assert result["cumulativeVolunteerHours"] == expected
    assert result["volunteerRequirementMet"] is (expected >= 85)
