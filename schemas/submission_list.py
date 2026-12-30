from datetime import UTC, date, datetime
from decimal import Decimal

from pydantic import BaseModel, Field, field_serializer, field_validator

from schemas.common import KST


class SubmissionListRow(BaseModel):
    submission_id: int
    student_id: int
    student_name: str
    student_number: int | None
    area_name: str
    item_name: str | None
    detail: str | None
    achieved_value: str | None = None
    activity_date: date | None
    status: str
    status_code: int
    approval_stage: str
    granted_score: Decimal | None
    reviewer_name: str | None = None
    reviewed_at: datetime | None = None
    version: int
    created_at: datetime

    @field_validator("created_at", "reviewed_at", mode="after")
    @classmethod
    def kst_date(cls, value):
        if value is None:
            return None
        return value.replace(tzinfo=UTC).astimezone(KST) if value.tzinfo is None else value.astimezone(KST)

    @field_serializer("granted_score", when_used="json")
    def score_number(self, value):
        return float(value) if value is not None else None


class StudentSubmissionRow(BaseModel):
    submission_id: int
    student_id: int
    item_id: int
    item_name: str | None
    detail: str | None = None
    achieved_value: str | None = None
    activity_date: date | None = None
    area_id: int
    area_name: str
    status_code: int
    status: str
    approval_stage: str
    score: float | None = Field(validation_alias="granted_score")
    reviewer_name: str | None = None
    reviewed_at: datetime | None = None
    version: int
    created_at: datetime

    @field_validator("created_at", "reviewed_at", mode="after")
    @classmethod
    def kst_date(cls, value):
        return SubmissionListRow.kst_date(value)


class StudentSubmissionsView(BaseModel):
    total: int
    items: list[StudentSubmissionRow]
