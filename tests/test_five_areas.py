import pytest

from services.calculator import calculate_cumulative_certification


@pytest.mark.parametrize("ids", [(1,), (1, 2, 3, 4), (1, 2, 3, 4, 4), (1, 2, 3, 4, 5)])
def test_certification_requires_five_distinct_areas(ids):
    areas = [{"area_id": i, "name": str(i), "max_score": 100} for i in ids]
    rows = [{"area_id": i, "item_id": i, "status_code": 3, "granted_score": 70} for i in set(ids)]
    cuts = {i: {"s_threshold_pct": 90, "a_threshold_pct": 80, "b_threshold_pct": 70} for i in ids}
    records = [{"status": "APPROVED", "approved_hours": 5} for _ in range(17)]
    result = calculate_cumulative_certification(areas, rows, [], records, thresholds_by_area=cuts)
    expected = ids == (1, 2, 3, 4, 5)
    assert result["graduationCertEligible"] is expected
    assert result["canPrintEvaluation"] is expected
    assert (result["certStatus"] == "인증 가능") is expected
