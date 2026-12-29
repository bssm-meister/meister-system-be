"""VOL-07~11: 저장소 경로·승인 시간·신청자·출처는 서버 전용 필드입니다."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import UploadFile
from pydantic import AliasChoices, Field, StringConstraints, field_serializer, field_validator, model_validator

from schemas.common import StrictBaseModel
from schemas.volunteer_plans import Content, Hours, Organization, PlanView, Title

RecordStatus = Literal["SUBMITTED", "APPROVED", "REJECTED", "CANCELLED"]
RecordSource = Literal["STUDENT", "TEACHER", "EXCEL_1365", "EXCEL_NEIS"]
RecordCategory = Literal["GENERAL", "ASSISTANT"]
Identifier = Annotated[int, Field(ge=1, le=2147483647)]


class RecordCreate(StrictBaseModel):
    plan_id: Identifier | None = None
    title: Title
    location_type: Literal["INSCHOOL", "OUTSCHOOL"]
    category: RecordCategory
    assistant_type: Literal["MEAL", "BROADCAST", "LIBRARY", "ENV"] | None = None
    organization: Organization
    activity_date: date
    applied_hours: Hours
    is_holiday: bool = False
    has_no_classes: bool = False
    special_reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=255)] | None = None
    activity_content: Content
    confirmation_number: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)] | None
    ) = None
    file: UploadFile = Field(exclude=True)

    @model_validator(mode="after")
    def validate_evidence(self):
        if self.plan_id is None and not self.confirmation_number:
            raise ValueError("비포털 개인 봉사는 승인된 계획서가 필요합니다.")
        if self.category == "ASSISTANT":
            if self.location_type != "INSCHOOL" or self.assistant_type is None:
                raise ValueError("교내 도우미는 교내 활동과 도우미 구분이 필요합니다.")
        elif self.assistant_type is not None:
            raise ValueError("일반 봉사에 도우미 구분을 지정할 수 없습니다.")
        return self


class RecordUpdate(StrictBaseModel):
    version: Identifier
    title: Title | None = Field(default=None, validation_alias=AliasChoices("title", "activity_name"))
    organization: Organization | None = None
    applied_hours: Hours | None = Field(default=None, validation_alias=AliasChoices("applied_hours", "hours"))
    approved_hours: Hours | None = None
    activity_content: Content | None = Field(default=None, validation_alias=AliasChoices("activity_content", "content"))
    review_comment: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None

    @field_validator("title", "organization", "applied_hours", "approved_hours", "activity_content", mode="before")
    @classmethod
    def reject_null(cls, value):
        if value is None:
            raise ValueError("수정 필드에 null을 지정할 수 없습니다.")
        return value

    @model_validator(mode="after")
    def require_change(self):
        if not self.model_fields_set - {"version"}:
            raise ValueError("수정할 필드가 필요합니다.")
        return self


class RecordView(StrictBaseModel):
    volunteer_id: int
    student_id: int
    year_id: int
    semester: int | None
    plan_id: int | None
    title: str
    location_type: Literal["INSCHOOL", "OUTSCHOOL"]
    category: RecordCategory
    assistant_type: str | None
    organization: str
    activity_date: date
    applied_hours: Decimal
    approved_hours: Decimal | None
    is_holiday: bool
    has_no_classes: bool
    special_reason: str | None
    activity_content: str | None
    source: RecordSource
    status: RecordStatus
    is_counted_as_volunteer: bool
    is_disciplinary: bool
    attachment_path: str | None
    review_comment: str | None
    reviewed_at: datetime | None
    version: int
    created_at: datetime
    updated_at: datetime

    @field_serializer("applied_hours", "approved_hours", when_used="json", return_type=float | None)
    def json_hours(self, value: Decimal | None) -> float | None:
        return None if value is None else float(value)

    @field_validator("created_at", "updated_at", "reviewed_at")
    @classmethod
    def normalize_kst(cls, value):
        return PlanView.normalize_kst(value)


class RecordList(StrictBaseModel):
    total: int
    items: list[RecordView]


class RecordDeleted(StrictBaseModel):
    volunteer_id: int
    deleted: bool = True
    version: int
