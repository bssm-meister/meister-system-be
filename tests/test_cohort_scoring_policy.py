from decimal import Decimal

import pytest
from pydantic import ValidationError

from schemas.volunteer_statistics import CohortScoringPolicy, CriteriaUpdate
from services.calculator import (
    calculate_attendance_score,
    calculate_cumulative_certification,
    calculate_green_mileage_score,
    calculate_student_certification,
    calculate_volunteer_records_score,
    default_cohort_scoring_policy,
    is_blood_donation_record,
    resolve_cohort_scoring_policy,
)
from services.student_annual_status import annual_status
from services.volunteer_criteria import DEFAULTS, _to_criteria_view


def test_default_cohort_policy_branches_by_admission_year():
    p2026 = default_cohort_scoring_policy(2026)
    assert p2026["attendance_base_score"] == Decimal(10)
    assert p2026["volunteer_mode"] == "COMBINED"
    assert p2026["volunteer_combined_max_hours"] == Decimal(80)
    assert p2026["volunteer_combined_rate_per_hour"] == Decimal("0.3")
    assert p2026["blood_donation_mode"] == "COMBINED"
    assert p2026["green_mileage_max_score"] == Decimal(10)

    for year in (2025, 2024):
        p = default_cohort_scoring_policy(year)
        assert p["attendance_base_score"] == Decimal(5)
        assert p["volunteer_mode"] == "SPLIT"
        assert p["volunteer_inschool_max_hours"] == Decimal(50)
        assert p["volunteer_inschool_rate_per_hour"] == Decimal("0.2")
        assert p["volunteer_outschool_max_hours"] == Decimal(35)
        assert p["volunteer_outschool_rate_per_hour"] == Decimal("0.2")
        assert p["blood_donation_mode"] == "SEPARATE"
        assert p["blood_donation_points_per_visit"] == Decimal(1)
        assert p["blood_donation_max_count"] == 3
        assert p["green_mileage_max_score"] == Decimal(5)


def test_blood_donation_separate_vs_combined_prevents_double_counting():
    records = [
        {"location_type": "INSCHOOL", "title": "교내 환경정화", "approved_hours": Decimal(50), "status": "APPROVED"},
        {"location_type": "OUTSCHOOL", "title": "도서관 봉사", "approved_hours": Decimal(30), "status": "APPROVED"},
        {"location_type": "OUTSCHOOL", "title": "사랑의 헌혈", "approved_hours": Decimal(4), "status": "APPROVED"},
        {"location_type": "OUTSCHOOL", "title": "대한적십자사", "activity_content": "전혈 헌혈 참여", "approved_hours": Decimal(4), "status": "APPROVED"},
        {"location_type": "OUTSCHOOL", "title": "헌혈 봉사", "approved_hours": Decimal(4), "status": "APPROVED"},
        {"location_type": "OUTSCHOOL", "title": "4회차 헌혈", "approved_hours": Decimal(4), "status": "APPROVED"},
        # 제외 대상: 미승인 / 징계 / 미산입
        {"location_type": "OUTSCHOOL", "title": "헌혈(반려)", "approved_hours": Decimal(4), "status": "REJECTED"},
        {"location_type": "OUTSCHOOL", "title": "징계 헌혈", "approved_hours": Decimal(4), "status": "APPROVED", "is_disciplinary": True},
        {"location_type": "OUTSCHOOL", "title": "미산입 헌혈", "approved_hours": Decimal(4), "status": "APPROVED", "is_counted_as_volunteer": False},
    ]

    assert is_blood_donation_record(records[2]) is True
    assert is_blood_donation_record(records[3]) is True
    assert is_blood_donation_record(records[0]) is False

    # 2025 입학생 기본 (SPLIT + SEPARATE): 교내 50*0.2=10 + 교외 30*0.2=6 + 헌혈 3회(cap)*1=3 = 19.00
    # 헌혈 4건(16시간)은 일반 교외 봉사시간에 이중 산입되지 않음!
    p2025 = default_cohort_scoring_policy(2025)
    assert calculate_volunteer_records_score(records, policy=p2025) == Decimal("19.00")

    # 헌혈을 합산(COMBINED)으로 토글하면: 교내 50*0.2=10 + 교외 cap(30+16, 35)*0.2=7 + 헌혈별도 0 = 17.00
    p2025_combined_blood = {**p2025, "blood_donation_mode": "COMBINED"}
    assert calculate_volunteer_records_score(records, policy=p2025_combined_blood) == Decimal("17.00")

    # 2026 입학생 기본 (COMBINED + COMBINED): 총 50+30+16=96h -> cap 80*0.3 = 24.00
    p2026 = default_cohort_scoring_policy(2026)
    assert calculate_volunteer_records_score(records, policy=p2026) == Decimal("24.00")

    # 2026에서 헌혈만 별도로 토글하면: 일반 80h*0.3=24 + 헌혈 3회*1=3 = 27.00
    p2026_sep_blood = {**p2026, "blood_donation_mode": "SEPARATE"}
    assert calculate_volunteer_records_score(records, policy=p2026_sep_blood) == Decimal("27.00")


def test_green_mileage_and_attendance_cohort_scaling():
    # 2026 (max 10)
    assert calculate_green_mileage_score(20, 0, grade=1, max_score=10) == Decimal("10.00")
    assert calculate_green_mileage_score(15, 0, grade=1, max_score=10) == Decimal("8.00")
    assert calculate_green_mileage_score(10, 0, grade=1, max_score=10) == Decimal("6.00")
    assert calculate_green_mileage_score(5, 0, grade=1, max_score=10) == Decimal("4.00")
    assert calculate_green_mileage_score(2, 0, grade=1, max_score=10) == Decimal("2.00")
    assert calculate_green_mileage_score(1, 2, grade=1, max_score=10) == Decimal("0.00")

    # 2025 (2학년, max 5, 10점 이상 만점)
    assert calculate_green_mileage_score(10, 0, grade=2, max_score=5) == Decimal("5.00")
    assert calculate_green_mileage_score(8, 0, grade=2, max_score=5) == Decimal("4.00")
    assert calculate_green_mileage_score(5, 0, grade=2, max_score=5) == Decimal("3.00")
    assert calculate_green_mileage_score(3, 0, grade=2, max_score=5) == Decimal("2.00")
    assert calculate_green_mileage_score(0, 0, grade=2, max_score=5) == Decimal("1.00")
    assert calculate_green_mileage_score(0, 1, grade=2, max_score=5) == Decimal("0.00")

    # 2024 (3학년 1학기, max 5, 6점 이상 만점)
    assert calculate_green_mileage_score(6, 0, grade=3, max_score=5) == Decimal("5.00")
    assert calculate_green_mileage_score(5, 0, grade=3, max_score=5) == Decimal("4.00")
    assert calculate_green_mileage_score(4, 0, grade=3, max_score=5) == Decimal("3.00")
    assert calculate_green_mileage_score(3, 0, grade=3, max_score=5) == Decimal("2.00")
    assert calculate_green_mileage_score(2, 0, grade=3, max_score=5) == Decimal("1.00")
    assert calculate_green_mileage_score(0, 1, grade=3, max_score=5) == Decimal("0.00")

    # 출결 기본 점수 분기
    assert calculate_attendance_score(1, 5, base_score=10, absence_penalty=1, minor_penalty="0.2") == Decimal("8.00")
    assert calculate_attendance_score(1, 5, base_score=5, absence_penalty=1, minor_penalty="0.2") == Decimal("3.00")


def test_resolve_cohort_scoring_policy_respects_overrides_and_isolates_legacy_scalars():
    limits = {
        **DEFAULTS,
        "attendance_base_score": Decimal(12),
        "volunteer_cert_max_hours": Decimal(90),
        "cohort_scoring_policies": {
            "2025": {
                "attendance_base_score": 6,
                "volunteer_mode": "SPLIT",
                "blood_donation_mode": "COMBINED",
                "green_mileage_max_score": 5,
            }
        },
    }
    # 명시적 2025 설정이 최우선
    p2025 = resolve_cohort_scoring_policy(2025, limits=limits)
    assert p2025["attendance_base_score"] == Decimal(6)
    assert p2025["blood_donation_mode"] == "COMBINED"

    # 명시적 설정이 없는 2024는 0013 단일값(12점)이 아니라 2024 코호트 기본값(5점) 사용
    p2024 = resolve_cohort_scoring_policy(2024, limits=limits)
    assert p2024["attendance_base_score"] == Decimal(5)
    assert p2024["blood_donation_mode"] == "SEPARATE"

    # 명시적 설정이 없는 2026은 0013 단일값을 폴백으로 사용
    p2026 = resolve_cohort_scoring_policy(2026, limits=limits)
    assert p2026["attendance_base_score"] == Decimal(12)
    assert p2026["volunteer_combined_max_hours"] == Decimal(90)


def test_criteria_schema_validation_and_view_population():
    with pytest.raises(ValidationError):
        CriteriaUpdate(year=2026, cohort_scoring_policies={"abc": CohortScoringPolicy()})
    with pytest.raises(ValidationError):
        CriteriaUpdate(year=2026, cohort_scoring_policies={"1899": CohortScoringPolicy()})
    with pytest.raises(ValidationError):
        CohortScoringPolicy(volunteer_mode="INVALID")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        CohortScoringPolicy(blood_donation_mode="INVALID")  # type: ignore[arg-type]

    view = _to_criteria_view(2026, dict(DEFAULTS))
    assert set(view.cohort_scoring_policies.keys()) == {"2026", "2025", "2024"}
    assert view.cohort_scoring_policies["2026"].volunteer_mode == "COMBINED"
    assert view.cohort_scoring_policies["2026"].blood_donation_mode == "COMBINED"
    assert view.cohort_scoring_policies["2025"].volunteer_mode == "SPLIT"
    assert view.cohort_scoring_policies["2025"].blood_donation_mode == "SEPARATE"
    assert view.cohort_scoring_policies["2024"].attendance_base_score == Decimal(5)


def test_annual_and_cumulative_status_use_cohort_policy_end_to_end():
    areas = [{"area_id": 1, "name": "인성/직업의식", "ratio_pct": 100, "max_score": 50}]
    thresholds = [{"area_id": 1, "grade": 0, "s_threshold_pct": 90, "a_threshold_pct": 80, "b_threshold_pct": 70}]
    vol_records = [
        {"location_type": "INSCHOOL", "title": "급식도우미", "approved_hours": Decimal(50), "status": "APPROVED"},
        {"location_type": "OUTSCHOOL", "title": "복지관 봉사", "approved_hours": Decimal(35), "status": "APPROVED"},
        {"location_type": "OUTSCHOOL", "title": "헌혈 1회", "approved_hours": Decimal(4), "status": "APPROVED"},
    ]
    merits = [{"type": "+", "points": Decimal(20), "grade": 1, "year_id": 1}]
    attendance = [{"absence_unexcused": 0, "tardy_unexcused": 0, "early_leave_unexcused": 0, "result_unexcused": 0}]

    # 2026년 입학 1학년: 출결 10 + 봉사(cap 80*0.3=24) + 그린 10 = 44.0
    res_2026 = annual_status(
        {"year": 2026, "grade": 1, "class_no": 1, "number": 1, "admission_year": 2026},
        areas, [], merits, None, {}, Decimal(89), thresholds,
        attendance_records=attendance, volunteer_records=vol_records,
    )
    assert res_2026["areas"][0]["score"] == 44.0

    # 2025년 입학 2학년: 출결 5 + 교내(50*0.2=10) + 교외(35*0.2=7) + 헌혈(1*1=1) + 그린 5 = 28.0
    res_2025 = annual_status(
        {"year": 2026, "grade": 2, "class_no": 1, "number": 1, "admission_year": 2025},
        areas, [], merits, None, {}, Decimal(89), thresholds,
        attendance_records=attendance, volunteer_records=vol_records,
    )
    assert res_2025["areas"][0]["score"] == 28.0

    # 누적 계산에서도 2025 코호트 적용: 출결 5 + 봉사 18 + 그린 5 = 28.0, 누적봉사시간 89h는 전체 인정
    cum_2025 = calculate_cumulative_certification(
        areas, [], merits, vol_records,
        thresholds_by_area={1: thresholds[0]},
        student_grade=2,
        admission_year=2025,
        attendance_records=attendance,
        apply_operating_plan_personality_rules=True,
    )
    assert cum_2025["areas"][0]["score"] == 28.0
    assert cum_2025["cumulativeVolunteerHours"] == 89.0

    # 명시적으로 2026에서 헌혈 별도 가산 설정 시 calculate_student_certification 반영 확인
    custom_2026 = {**default_cohort_scoring_policy(2026), "blood_donation_mode": "SEPARATE"}
    res_custom = calculate_student_certification(
        areas, [], merits,
        thresholds_by_area={1: thresholds[0]},
        student_grade=1,
        admission_year=2026,
        cohort_policy=custom_2026,
        volunteer_records=vol_records,
        attendance_records=attendance,
        apply_operating_plan_personality_rules=True,
    )
    # 출결 10 + 일반봉사(cap 80*0.3=24) + 헌혈 1 + 그린 10 = 45.0
    assert res_custom["areas"][0]["score"] == 45.0


@pytest.mark.asyncio
async def test_load_annual_status_does_not_override_cohort_cap_with_grade_goal_hours(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock

    from services import student_annual_status as service

    areas = [{"area_id": 1, "name": "인성/직업의식", "ratio_pct": 100, "max_score": Decimal(50)}]
    vol_records = [
        {"location_type": "INSCHOOL", "title": "급식도우미", "approved_hours": Decimal(50), "status": "APPROVED"},
        {"location_type": "OUTSCHOOL", "title": "복지관 봉사", "approved_hours": Decimal(39), "status": "APPROVED"},
    ]
    cursor = AsyncMock()
    cursor.fetchone.side_effect = [
        {"year_id": 1, "year": 2026, "grade": 1, "class_no": 1, "number": 1, "admission_year": 2026},
        None,  # policy
        {"hours": Decimal(89)},
    ]
    cursor.fetchall.side_effect = [
        areas,
        [],  # submissions
        [],  # groups
        [{"type": "+", "points": Decimal(20), "grade": 1, "year_id": 1}],  # merits
        vol_records,
        [{"absence_unexcused": 0, "tardy_unexcused": 0, "early_leave_unexcused": 0, "result_unexcused": 0}],
    ]
    conn = MagicMock()
    conn.cursor.return_value.__aenter__.return_value = cursor
    monkeypatch.setattr(service, "load_thresholds", AsyncMock(return_value=[
        {"area_id": 1, "grade": 0, "s_threshold_pct": 90, "a_threshold_pct": 80, "b_threshold_pct": 70},
    ]))
    monkeypatch.setattr(service, "read_limits", AsyncMock(return_value={
        **DEFAULTS,
        "grade_1_goal_hours": Decimal(85),  # 졸업 목표 시간(85h)이 인증 상한(80h)을 덮어쓰면 안 됨
        "cohort_scoring_policies": {},
    }))

    status = await service.load_annual_status(conn, 1, 2026)

    # 출결 10 + 봉사 cap(80*0.3=24) + 그린 10 = 44.0 (85*0.3=25.5 -> 45.5가 되면 버그)
    assert status["areas"][0]["score"] == 44.0
