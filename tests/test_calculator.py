"""
tests/test_calculator.py - DATA-01 배점·졸업 인증 엔진(services/calculator.py) 단위 테스트.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from core.exceptions import AppException, ErrorCode
from services.calculator import (
    SCORING_TYPE_LOOKUP_TABLE,
    SCORING_TYPE_PERCENTILE_RANK,
    SCORING_TYPE_TIERED_DECAY,
    SCORING_TYPE_WEIGHTED_SUM,
    _match_range_condition,
    calculate_area_grade,
    calculate_cumulative_certification,
    calculate_recommended_score,
    calculate_student_certification,
    copy_criteria_from_year,
    evaluate_composite_rule,
    parse_grade,
    parse_numeric_score,
    to_decimal,
)


def test_to_decimal_safe_against_none_nan_and_invalid_default() -> None:
    assert to_decimal(None, "None") == Decimal(0)
    assert to_decimal("", "invalid") == Decimal(0)
    assert to_decimal("NaN", "5") == Decimal(5)
    assert to_decimal("Infinity", "5") == Decimal(5)
    assert to_decimal(True, "3") == Decimal(3)
    assert to_decimal("12.34") == Decimal("12.34")


def test_parse_grade_and_numeric_score_no_false_positives() -> None:
    # 소문자 관사 'a' 오탐 방지
    assert parse_grade("this is a test sentence") is None
    assert parse_grade("1등급") == "1등급"
    assert parse_grade("등급: B") == "B"
    assert parse_grade("S") == "S"

    # 날짜 및 학년/반/번 제거 후 점수 정확 추출
    assert parse_numeric_score("2026-03-01 2학년 1반 95점") == Decimal(95)
    assert parse_numeric_score("3차 대회 87.5점 획득") == Decimal("87.5")


def test_match_range_condition_compound_bounds() -> None:
    assert _match_range_condition(Decimal(80), "70이상~89이하") is True
    assert _match_range_condition(Decimal(95), "70이상~89이하") is False
    assert _match_range_condition(Decimal(65), "70이상~89이하") is False
    assert _match_range_condition(Decimal(75), "70<=x<=89") is True
    assert _match_range_condition(Decimal(90), "70<=x<=89") is False
    assert _match_range_condition(Decimal(89), "70이상90미만") is True
    assert _match_range_condition(Decimal(90), "70이상90미만") is False


def test_tiered_decay_no_double_decay_and_lookup_table_sorting() -> None:
    # TIERED_DECAY: 단일 추천 점수는 원점수 유지, 복합 집계에서만 rates 1회 적용
    cfg = {"type": "TIERED_DECAY", "rates": [0.8, 0.5, 0.25]}
    rec = calculate_recommended_score(
        SCORING_TYPE_TIERED_DECAY,
        item_max_score=100,
        rule_config=cfg,
        numeric_value=50,
    )
    assert rec == 50.0
    agg = evaluate_composite_rule([rec, 40], rule_config=cfg, item_max_limit=100)
    # 50 * 0.8 + 40 * 0.5 = 40 + 20 = 60.0 (이중 감쇄 시 50*0.8*0.8 = 32로 왜곡됨)
    assert agg == 60.0

    # LOOKUP_TABLE: 미정렬 rules에서도 상위 구간 정확 매칭
    unsorted_rules = [
        {"condition_value": "60이상", "score": 10},
        {"condition_value": "80이상", "score": 20},
        {"condition_value": "90이상", "score": 30},
    ]
    assert (
        calculate_recommended_score(
            SCORING_TYPE_LOOKUP_TABLE,
            item_max_score=30,
            scoring_rules=unsorted_rules,
            numeric_value=95,
        )
        == 30.0
    )


def test_percentile_rank_missing_input_and_weighted_sum_and_best_with_bonus() -> None:
    # PERCENTILE_RANK 입력 누락 시 만점(100.0)이 아닌 0.0 반환
    assert (
        calculate_recommended_score(
            SCORING_TYPE_PERCENTILE_RANK,
            item_max_score=100,
            rule_config={"type": "PERCENTILE_RANK", "cutoffs": [10, 30], "scores": [100, 80, 60]},
            percentile=None,
            numeric_value=None,
        )
        == 0.0
    )
    assert (
        calculate_recommended_score(
            SCORING_TYPE_PERCENTILE_RANK,
            item_max_score=100,
            rule_config={"type": "PERCENTILE_RANK", "cutoffs": [10, 30], "scores": [100, 80, 60]},
            percentile=25,
        )
        == 80.0
    )

    # WEIGHTED_SUM: 정렬하지 않고 입력 순서별 가중치 적용
    w_score = evaluate_composite_rule(
        [10, 100],
        rule_config={"type": "WEIGHTED_SUM", "weights": [0.2, 0.8]},
        item_max_limit=100,
        scoring_type=SCORING_TYPE_WEIGHTED_SUM,
    )
    assert w_score == 82.0  # 10*0.2 + 100*0.8 = 82.0

    # BEST_WITH_BONUS: 0점 제출물은 추가 가산점 건수에서 제외
    b_score = evaluate_composite_rule(
        [20, 0, 0, -5],
        rule_config={"type": "BEST_WITH_BONUS", "bonus_per_extra": 2, "bonus_cap": 6},
        item_max_limit=30,
    )
    assert b_score == 20.0
    b_score_pos = evaluate_composite_rule(
        [20, 10, 0],
        rule_config={"type": "BEST_WITH_BONUS", "bonus_per_extra": 2, "bonus_cap": 6},
        item_max_limit=30,
    )
    assert b_score_pos == 22.0


def test_student_and_cumulative_certification_net_demerits_lowercase_appeal_and_caps() -> None:
    areas = [{"area_id": 1, "name": "전공역량", "max_score": 100}]
    submissions = [
        # 승인 3건, max_count_per_year=2 -> 상위 2건(45+45=90)만 인정, max_score_per_grade=85 상한 적용 -> 85점
        {
            "area_id": 1,
            "item_id": 10,
            "status_code": 3,
            "granted_score": 45,
            "max_count_per_year": 2,
            "max_score_per_grade": 85,
            "target_grade": 2,
        },
        {
            "area_id": 1,
            "item_id": 10,
            "status_code": 3,
            "granted_score": 45,
            "max_count_per_year": 2,
            "max_score_per_grade": 85,
            "target_grade": 2,
        },
        {
            "area_id": 1,
            "item_id": 10,
            "status_code": 3,
            "granted_score": 30,
            "max_count_per_year": 2,
            "max_score_per_grade": 85,
            "target_grade": 2,
        },
        # 타 학년 항목(target_grade=3)은 2학년 학생 집계에서 제외
        {
            "area_id": 1,
            "item_id": 11,
            "status_code": 3,
            "granted_score": 15,
            "target_grade": 3,
        },
        # status_code=6 (이의신청 검토중) -> pendingCount 포함
        {
            "area_id": 1,
            "item_id": 12,
            "status_code": 6,
            "granted_score": 0,
        },
    ]
    # 소문자 "demerit" 2점 + 상점 "+" 5점 => activeDemerits=2, activeMerits=5, netDemerits=0
    merits = [
        {"type": "demerit", "points": 2, "is_reflected": True, "is_deleted": False},
        {"type": "+", "points": 5, "is_reflected": True, "is_deleted": False},
    ]
    # 순벌점만 달라지는 졸업 판정을 위해 나머지 네 영역도 달성한다.
    for aid in range(2, 6):
        areas.append({
            "area_id": aid, "name": str(aid), "max_score": 100,
            "thresholds": {"s_threshold_pct": 90, "a_threshold_pct": 80, "b_threshold_pct": 70},
        })
        submissions.append({"area_id": aid, "item_id": aid, "status_code": 3, "granted_score": 80})
    volunteers = [
        {"status": "APPROVED", "approved_hours": 90, "is_counted_as_volunteer": True, "is_disciplinary": False}
    ]

    thresholds = {1: {"s_threshold_pct": 90, "a_threshold_pct": 80, "b_threshold_pct": 70}}
    res = calculate_student_certification(areas, submissions, merits, student_grade=2, thresholds_by_area=thresholds)
    assert res["areas"][0]["score"] == 85.0
    assert res["pendingCount"] == 1
    assert res["areas"][0]["pendingCount"] == 1
    assert res["activeDemerits"] == 2.0
    assert res["activeMerits"] == 5.0
    assert res["netDemerits"] == 0.0
    assert res["totalMeritScore"] == 3.0

    # 순벌점 0이므로 졸업 인증 통과 (기존 activeDemerits <= 0 버그 시 False 오판)
    cum_ok = calculate_cumulative_certification(areas, submissions, merits, volunteers, thresholds_by_area=thresholds)
    assert cum_ok["demeritRequirementMet"] is True
    assert cum_ok["graduationCertEligible"] is True

    # 순벌점이 양수(벌점 5 - 상점 2 = 3)이면 졸업 인증 불가
    bad_merits = [
        {"type": "demerit", "points": 5, "is_reflected": True, "is_deleted": False},
        {"type": "merit", "points": 2, "is_reflected": True, "is_deleted": False},
    ]
    cum_fail = calculate_cumulative_certification(
        areas, submissions, bad_merits, volunteers, thresholds_by_area=thresholds
    )
    assert cum_fail["netDemerits"] == 3.0
    assert cum_fail["demeritRequirementMet"] is False
    assert cum_fail["graduationCertEligible"] is False

    # 동적 등급 경계 확인
    assert calculate_area_grade(85, 100, thresholds[1]) == "A"
    assert calculate_area_grade(90, 100, {**thresholds[1], "s_min_score": 95}) == "A"


@pytest.mark.security
@pytest.mark.parametrize(
    "thresholds",
    [None, {}, {"s_threshold_pct": 90}, {"s_threshold_pct": 80, "a_threshold_pct": 90, "b_threshold_pct": 70}],
)
def test_missing_or_invalid_thresholds_fail_closed(thresholds) -> None:
    with pytest.raises(AppException) as exc:
        calculate_area_grade(90, 100, thresholds, strict_thresholds=True)
    assert exc.value.error_code == ErrorCode.CONFLICT


@pytest.mark.asyncio
async def test_copy_criteria_rejects_same_year() -> None:
    with pytest.raises(AppException) as exc:
        await copy_criteria_from_year(None, source_year=2026, target_year=2026)
    assert exc.value.error_code == ErrorCode.VALIDATION_ERROR
