"""8차 QA 회귀 테스트: 순벌점 정밀 판정 및 다학년도 누적 집계 영역+그룹명 격리."""

from decimal import Decimal

import pytest

from services.calculator import calculate_cumulative_certification


def _base_areas():
    return [
        {"area_id": 1, "name": "직업기초능력", "max_score": Decimal("90.00")},
        {"area_id": 2, "name": "전문기술역량", "max_score": Decimal("270.00")},
        {"area_id": 3, "name": "인성/직업의식", "max_score": Decimal("180.00")},
        {"area_id": 4, "name": "인문학적 소양", "max_score": Decimal("180.00")},
        {"area_id": 5, "name": "외국어 능력", "max_score": Decimal("180.00")},
    ]


def _base_thresholds():
    return {
        aid: {"s_threshold_pct": 90, "a_threshold_pct": 80, "b_threshold_pct": 70}
        for aid in (1, 2, 3, 4, 5)
    }


def _base_submissions(area1_score=80, area1_group_name="직업기초그룹"):
    return [
        {
            "area_id": 101,
            "area_name": "직업기초능력",
            "item_id": 1001,
            "item_name": "기초평가",
            "status_code": 3,
            "granted_score": Decimal(str(area1_score)),
            "scoring_type": 1,
            "item_max_score": Decimal("90.00"),
            "group_id": 9001,
            "group_name": area1_group_name,
            "activity_year_id": 1,
        },
        {
            "area_id": 102,
            "area_name": "전문기술역량",
            "item_id": 1002,
            "item_name": "전공프로젝트",
            "status_code": 3,
            "granted_score": Decimal("189.00"),
            "scoring_type": 1,
            "item_max_score": Decimal("270.00"),
            "group_id": None,
            "group_name": None,
            "activity_year_id": 1,
        },
        {
            "area_id": 103,
            "area_name": "인성/직업의식",
            "item_id": 1003,
            "item_name": "인성활동",
            "status_code": 3,
            "granted_score": Decimal("126.00"),
            "scoring_type": 1,
            "item_max_score": Decimal("180.00"),
            "activity_year_id": 1,
        },
        {
            "area_id": 104,
            "area_name": "인문학적 소양",
            "item_id": 1004,
            "item_name": "독서활동",
            "status_code": 3,
            "granted_score": Decimal("126.00"),
            "scoring_type": 1,
            "item_max_score": Decimal("180.00"),
            "activity_year_id": 1,
        },
        {
            "area_id": 105,
            "area_name": "외국어 능력",
            "item_id": 1005,
            "item_name": "영어읽기",
            "status_code": 3,
            "granted_score": Decimal("126.00"),
            "scoring_type": 1,
            "item_max_score": Decimal("180.00"),
            "activity_year_id": 1,
        },
    ]


@pytest.mark.parametrize(
    "demerit,expected_eligible,expected_demerit_ok",
    [
        ("1.00", True, True),   # 순벌점 0.00 -> 적격
        ("1.04", False, False), # 순벌점 0.04 -> 반올림 전 > 0 이므로 부적격!
        ("1.05", False, False), # 순벌점 0.05 -> 부적격
        ("1.10", False, False), # 순벌점 0.10 -> 부적격
    ],
)
def test_qa8_net_demerits_not_rounded_for_graduation_eligibility(
    demerit: str, expected_eligible: bool, expected_demerit_ok: bool
):
    result = calculate_cumulative_certification(
        areas=_base_areas(),
        submissions=_base_submissions(),
        merits=[
            {"type": "+", "points": Decimal("1.00"), "is_reflected": True, "is_deleted": False},
            {"type": "-", "points": Decimal(demerit), "is_reflected": True, "is_deleted": False},
        ],
        thresholds_by_area=_base_thresholds(),
        volunteer_records=[
            {"status": "APPROVED", "approved_hours": Decimal("85.0"), "is_counted_as_volunteer": True}
        ],
        apply_operating_plan_personality_rules=False,
    )
    assert result["demeritRequirementMet"] is expected_demerit_ok
    assert result["graduationCertEligible"] is expected_eligible
    if demerit == "1.04":
        assert result["netDemeritsExact"] == pytest.approx(0.04)


def test_qa8_cumulative_groups_isolated_by_area():
    # 서로 다른 영역(직업기초능력 상한 90 vs 전문기술역량 상한 30)에 동일한 그룹명 '공통그룹' 존재
    item_groups = {
        11: {
            "group_id": 11,
            "area_id": 1,
            "area_name": "직업기초능력",
            "name": "공통그룹",
            "max_score": Decimal("90.00"),
            "aggregation_type": "SUM_CAP",
        },
        22: {
            "group_id": 22,
            "area_id": 2,
            "area_name": "전문기술역량",
            "name": "공통그룹",
            "max_score": Decimal("30.00"),
            "aggregation_type": "SUM_CAP",
        },
    }
    res_same_name = calculate_cumulative_certification(
        areas=_base_areas(),
        submissions=_base_submissions(area1_score=80, area1_group_name="공통그룹"),
        merits=[],
        thresholds_by_area=_base_thresholds(),
        item_groups=item_groups,
        volunteer_records=[
            {"status": "APPROVED", "approved_hours": Decimal("85.0"), "is_counted_as_volunteer": True}
        ],
        apply_operating_plan_personality_rules=False,
    )
    area1 = next(a for a in res_same_name["areas"] if a["areaId"] == 1)
    assert area1["score"] == 80.0
    assert area1["grade"] == "A"
    assert res_same_name["totalScore"] == 647.0
    assert res_same_name["graduationCertEligible"] is True


def test_cumulative_merges_differing_yearly_item_max_scores():
    subs = _base_submissions()
    # 같은 항목명(기초평가)이 연도별로 상한이 달라도 409 없이 누적 합산되어야 함
    subs[0]["item_max_score"] = Decimal("40.00")
    subs[0]["granted_score"] = Decimal("30.00")
    subs.append(
        {
            "area_id": 101,
            "area_name": "직업기초능력",
            "item_id": 2001,
            "item_name": "기초평가",
            "status_code": 3,
            "granted_score": Decimal("50.00"),
            "scoring_type": 1,
            "item_max_score": Decimal("90.00"),
            "group_id": None,
            "group_name": None,
            "activity_year_id": 2,
        }
    )
    res = calculate_cumulative_certification(
        areas=_base_areas(),
        submissions=subs,
        merits=[],
        thresholds_by_area=_base_thresholds(),
        volunteer_records=[],
        apply_operating_plan_personality_rules=False,
    )
    area1 = next(a for a in res["areas"] if a["areaId"] == 1)
    assert area1["score"] == 80.0
