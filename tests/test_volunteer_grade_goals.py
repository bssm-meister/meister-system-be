from decimal import Decimal

from schemas.volunteer_statistics import CriteriaUpdate
from services.calculator import (
    calculate_cumulative_certification,
    calculate_student_certification,
    calculate_volunteer_certification_score,
)
from services.volunteer_criteria import DEFAULTS, _to_criteria_view, goal_for_grade


def test_goal_for_grade_uses_grade_specific_or_falls_back():
    limits = {
        **DEFAULTS,
        "graduation_goal_hours": Decimal(85),
        "grade_1_goal_hours": Decimal(20),
        "grade_2_goal_hours": None,
        "grade_3_goal_hours": Decimal(60),
    }
    assert goal_for_grade(limits, 1) == Decimal(20)
    assert goal_for_grade(limits, 2) == Decimal(85)
    assert goal_for_grade(limits, 3) == Decimal(60)
    assert goal_for_grade(limits, None) == Decimal(85)


def test_to_criteria_view_fills_unset_grades_with_graduation_goal():
    limits = {
        **DEFAULTS,
        "graduation_goal_hours": Decimal(70),
        "grade_1_goal_hours": Decimal(25),
        "grade_2_goal_hours": None,
        "grade_3_goal_hours": None,
    }
    view = _to_criteria_view(2026, limits)
    assert view.graduation_goal_hours == Decimal(70)
    assert view.grade_1_goal_hours == Decimal(25)
    assert view.grade_2_goal_hours == Decimal(70)
    assert view.grade_3_goal_hours == Decimal(70)


def test_criteria_update_accepts_grade_targets_and_legacy_payload():
    legacy = CriteriaUpdate(year=2026, total_target_hours=80)
    assert legacy.grade_1_target_hours is None
    assert legacy.grade_2_target_hours is None
    assert legacy.grade_3_target_hours is None

    per_grade = CriteriaUpdate(
        year=2026,
        total_target_hours=85,
        grade_1_target_hours=20,
        grade_2_target_hours=40,
        grade_3_target_hours=85,
    )
    assert per_grade.grade_1_target_hours == Decimal(20)
    assert per_grade.grade_2_target_hours == Decimal(40)
    assert per_grade.grade_3_target_hours == Decimal(85)


def test_calculator_respects_grade_volunteer_max_hours_and_required_hours():
    areas = [{"area_id": 1, "name": "인성/직업의식", "ratio_pct": 100, "max_score": 40}]
    # 30시간 봉사: 기본 cap 80시간이면 9.00점, 1학년 cap 20시간이면 6.00점
    res_default = calculate_student_certification(
        areas,
        [],
        [],
        student_grade=1,
        volunteer_hours=Decimal(30),
        apply_operating_plan_personality_rules=True,
    )
    res_grade1 = calculate_student_certification(
        areas,
        [],
        [],
        student_grade=1,
        volunteer_hours=Decimal(30),
        volunteer_max_hours=Decimal(20),
        apply_operating_plan_personality_rules=True,
    )
    assert calculate_volunteer_certification_score(30, max_hours=20) == Decimal("6.00")
    assert res_default["areas"][0]["score"] > res_grade1["areas"][0]["score"]

    cum = calculate_cumulative_certification(
        areas,
        [],
        [],
        [{"approved_hours": Decimal(20), "status": "APPROVED", "is_counted_as_volunteer": True, "is_disciplinary": False}],
        required_volunteer_hours=Decimal(20),
        volunteer_max_hours=Decimal(20),
        student_grade=1,
        apply_operating_plan_personality_rules=True,
    )
    assert cum["requiredVolunteerHours"] == 20.0
    assert cum["volunteerRequirementMet"] is True
