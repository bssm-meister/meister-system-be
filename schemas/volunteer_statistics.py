"""봉사 통계·연도별 상한의 공개 계약."""

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field, computed_field, model_validator

from schemas.common import StrictBaseModel
from schemas.partc_common import JsonDecimal

GRADUATION_HOURS = Decimal(85)
Limit = Annotated[Decimal, Field(gt=0, max_digits=5, decimal_places=2, multiple_of=Decimal("0.5"))]


class CohortScoringPolicy(StrictBaseModel):
    """입학년도별 인성/직업의식 배점 정책."""

    attendance_base_score: JsonDecimal = Field(default=Decimal(10), ge=0, le=100)
    attendance_absence_penalty: JsonDecimal = Field(default=Decimal(1), ge=0, le=100)
    attendance_minor_penalty: JsonDecimal = Field(default=Decimal("0.2"), ge=0, le=100)
    volunteer_mode: Literal["COMBINED", "SPLIT"] = "COMBINED"
    volunteer_combined_max_hours: JsonDecimal = Field(default=Decimal(80), ge=0, le=Decimal("999.5"))
    volunteer_combined_rate_per_hour: JsonDecimal = Field(default=Decimal("0.3"), ge=0, le=10)
    volunteer_inschool_max_hours: JsonDecimal = Field(default=Decimal(50), ge=0, le=Decimal("999.5"))
    volunteer_inschool_rate_per_hour: JsonDecimal = Field(default=Decimal("0.2"), ge=0, le=10)
    volunteer_outschool_max_hours: JsonDecimal = Field(default=Decimal(35), ge=0, le=Decimal("999.5"))
    volunteer_outschool_rate_per_hour: JsonDecimal = Field(default=Decimal("0.2"), ge=0, le=10)
    blood_donation_mode: Literal["COMBINED", "SEPARATE"] = "COMBINED"
    blood_donation_points_per_visit: JsonDecimal = Field(default=Decimal(1), ge=0, le=20)
    blood_donation_max_count: int = Field(default=3, ge=0, le=20)
    green_mileage_max_score: JsonDecimal = Field(default=Decimal(10), ge=0, le=100)
    green_mileage_full_merit_points: JsonDecimal | None = Field(default=None, ge=0, le=100)


class CriteriaUpdate(StrictBaseModel):
    year: int = Field(ge=2000, le=2199)
    total_target_hours: Limit = Field(default=GRADUATION_HOURS, le=Decimal("999.5"))
    grade_1_target_hours: Limit | None = Field(default=None, le=Decimal("999.5"))
    grade_2_target_hours: Limit | None = Field(default=None, le=Decimal("999.5"))
    grade_3_target_hours: Limit | None = Field(default=None, le=Decimal("999.5"))
    weekday_max_hours: Limit = Field(default=Decimal(2), le=2)
    weekday_reason_max_hours: Limit = Field(default=Decimal(8), le=8)
    holiday_max_hours: Limit = Field(default=Decimal(8), le=8)
    semester_assistant_max_hours: Limit = Field(default=Decimal(20), le=20)
    attendance_base_score: Decimal | None = Field(default=None, ge=0, le=100)
    attendance_absence_penalty: Decimal | None = Field(default=None, ge=0, le=100)
    attendance_minor_penalty: Decimal | None = Field(default=None, ge=0, le=100)
    volunteer_cert_max_hours: Decimal | None = Field(default=None, ge=0, le=999.5)
    volunteer_rate_per_hour: Decimal | None = Field(default=None, ge=0, le=10)
    cohort_scoring_policies: dict[str, CohortScoringPolicy] | None = None

    @model_validator(mode="after")
    def invariant(self):
        if self.weekday_max_hours > min(self.weekday_reason_max_hours, self.holiday_max_hours):
            raise ValueError("예외 상한은 기본 상한 이상이어야 합니다.")
        if self.cohort_scoring_policies is not None:
            for key in self.cohort_scoring_policies:
                if not key.isdigit() or not (1900 <= int(key) <= 2199):
                    raise ValueError(f"올바르지 않은 입학년도 키입니다: {key}")
        return self


class CriteriaView(StrictBaseModel):
    year: int
    graduation_goal_hours: JsonDecimal
    grade_1_goal_hours: JsonDecimal
    grade_2_goal_hours: JsonDecimal
    grade_3_goal_hours: JsonDecimal
    weekday_daily_cap_hours: JsonDecimal
    weekday_max_special_cap_hours: JsonDecimal
    holiday_daily_cap_hours: JsonDecimal
    assistant_semester_cap_hours: JsonDecimal
    attendance_base_score: JsonDecimal = Decimal(10)
    attendance_absence_penalty: JsonDecimal = Decimal(1)
    attendance_minor_penalty: JsonDecimal = Decimal("0.2")
    volunteer_cert_max_hours: JsonDecimal = Decimal(80)
    volunteer_rate_per_hour: JsonDecimal = Decimal("0.3")
    cohort_scoring_policies: dict[str, CohortScoringPolicy] = Field(default_factory=dict)


class SemesterHours(StrictBaseModel):
    year: int
    semester: int | None
    hours: JsonDecimal


class VolunteerStats(StrictBaseModel):
    student_id: int
    goal_hours: JsonDecimal
    cumulative_hours: JsonDecimal
    achievement_percentage: JsonDecimal
    is_satisfied: bool
    hours_needed: JsonDecimal
    by_source: dict[str, JsonDecimal]
    by_semester: list[SemesterHours]
    hours_by_year: dict[str, JsonDecimal]
    semester_assistant_hours: JsonDecimal
    disciplinary_hours: JsonDecimal

    @computed_field
    @property
    def target_hours(self) -> JsonDecimal:
        return self.goal_hours

    @computed_field
    @property
    def fulfillment_rate(self) -> JsonDecimal:
        return self.achievement_percentage

    @computed_field
    @property
    def is_85h_fulfilled(self) -> bool:
        return self.is_satisfied


class SummaryRow(StrictBaseModel):
    student_id: int
    name: str
    student_number: int
    cumulative_hours: JsonDecimal
    is_satisfied: bool
    hours_needed: JsonDecimal


class SummaryPage(StrictBaseModel):
    total: int
    items: list[SummaryRow]


class VolunteerSimulateRequest(StrictBaseModel):
    additional_hours: Decimal = Field(ge=0, le=Decimal("999.5"), max_digits=5, decimal_places=2)


class VolunteerSimulateResult(StrictBaseModel):
    current_hours: float
    additional_hours: float
    projected_hours: float
    recognized_hours_cap: float = 80.0
    current_recognized_hours: float
    projected_recognized_hours: float
    current_score: float
    projected_score: float
    score_delta: float
    max_cert_score: float = 24.0
    is_saved: Literal[False] = False
