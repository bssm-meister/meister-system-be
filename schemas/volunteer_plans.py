"""Part C 사전 계획서 DTO. 권한·상태·파일 경로는 서버가 결정합니다."""

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import UploadFile
from pydantic import AliasChoices, Field, StringConstraints, field_serializer, field_validator, model_validator

from schemas.common import KST, StrictBaseModel

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Organization = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150)]
Content = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=10000)]
Hours = Annotated[Decimal, Field(gt=0, le=Decimal("999.5"), multiple_of=Decimal("0.5"), allow_inf_nan=False)]
PlanStatus = Literal["SUBMITTED", "APPROVED", "REJECTED", "CANCELLED"]


class PlanCreate(StrictBaseModel):
    title: Title
    location_type: Literal["INSCHOOL", "OUTSCHOOL"]
    category: Literal["GENERAL", "ASSISTANT"]
    organization: Organization
    start_date: date
    end_date: date
    estimated_hours: Hours
    is_holiday: bool = False
    has_no_classes: bool = False
    special_reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=255)] | None = None
    plan_content: Content
    file: UploadFile | None = Field(default=None, exclude=True)

    @model_validator(mode="after")
    def validate_period(self):
        if self.end_date < self.start_date or (self.end_date - self.start_date).days > 365:
            raise ValueError("활동 기간은 시작일 이후 366일 이내여야 합니다.")
        if self.category == "ASSISTANT" and self.location_type != "INSCHOOL":
            raise ValueError("교내 도우미 활동은 교내에서만 신청할 수 있습니다.")
        return self


class PlanUpdate(StrictBaseModel):
    version: int = Field(ge=1, le=2147483647)
    title: Title | None = Field(default=None, validation_alias=AliasChoices("title", "activity_name"))
    organization: Organization | None = None
    estimated_hours: Hours | None = Field(
        default=None, validation_alias=AliasChoices("estimated_hours", "expected_hours")
    )
    plan_content: Content | None = None

    @field_validator("title", "organization", "estimated_hours", "plan_content", mode="before")
    @classmethod
    def reject_explicit_null(cls, value):
        if value is None:
            raise ValueError("수정 필드에 null을 지정할 수 없습니다.")
        return value

    @model_validator(mode="after")
    def require_change(self):
        if not self.model_fields_set - {"version"}:
            raise ValueError("수정할 필드를 하나 이상 지정해야 합니다.")
        return self


class PlanReview(StrictBaseModel):
    status: Literal["APPROVED", "REJECTED"]
    version: int = Field(ge=1, le=2147483647)
    review_comment: Annotated[str, StringConstraints(strip_whitespace=True, max_length=10000)] | None = None


class PlanView(StrictBaseModel):
    plan_id: int
    student_id: int
    year_id: int
    title: str
    location_type: Literal["INSCHOOL", "OUTSCHOOL"]
    category: Literal["GENERAL", "ASSISTANT"]
    organization: str
    start_date: date
    end_date: date
    estimated_hours: Decimal
    is_holiday: bool
    has_no_classes: bool
    special_reason: str | None
    plan_content: str
    has_attachment: bool
    attachment_path: str | None = Field(
        description="기존 업로드 티켓 API에 전달할 UUID 논리 경로. 직접 다운로드는 불가합니다."
    )
    status: PlanStatus
    review_comment: str | None
    reviewed_at: datetime | None
    version: int
    created_at: datetime
    updated_at: datetime

    @field_serializer("estimated_hours", when_used="json", return_type=float)
    def json_hours(self, value: Decimal) -> float:
        # 계산은 Decimal로 유지합니다. 검증된 0.5시간 단위는 이진수로 정확히 표현됩니다.
        return float(value)

    @field_validator("created_at", "updated_at", "reviewed_at")
    @classmethod
    def normalize_kst(cls, value):
        if value is None:
            return None
        return (value.replace(tzinfo=UTC) if value.tzinfo is None else value).astimezone(KST)


class PlanList(StrictBaseModel):
    total: int
    items: list[PlanView]


class PlanDeleted(StrictBaseModel):
    plan_id: int
    deleted: bool = True
    version: int
