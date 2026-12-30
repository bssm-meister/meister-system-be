from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, field_serializer, field_validator

from schemas.common import KST


class SubmissionLogView(BaseModel):
    log_id: int
    action_type: str
    old_status_code: int | None
    new_status_code: int
    old_score: Decimal | None
    new_score: Decimal | None
    comment: str | None
    modifier_name: str | None = None
    created_at: datetime

    @field_validator("created_at", mode="after")
    @classmethod
    def kst_date(cls, value):
        return value.replace(tzinfo=UTC).astimezone(KST) if value.tzinfo is None else value.astimezone(KST)

    @field_serializer("old_score", "new_score", when_used="json")
    def score_number(self, value):
        return float(value) if value is not None else None


class SubmissionDetailView(BaseModel):
    submission_id: int
    student_id: int
    item_id: int
    item_name: str | None
    scoring_type: int | None = None
    rule_config: dict[str, Any] | None = None
    achieved_value: str | None = None
    detail: str | None
    description: str | None
    activity_date: date | None
    file_path: str | None
    original_filename: str | None
    link_url: str | None
    status: str
    status_code: int
    approval_stage: str
    granted_score: Decimal | None
    teacher_comment: str | None
    reviewer_name: str | None = None
    reviewed_at: datetime | None = None
    version: int
    logs: list[SubmissionLogView]

    @field_validator("reviewed_at", mode="after")
    @classmethod
    def kst_reviewed_at(cls, value):
        if value is None:
            return None
        return value.replace(tzinfo=UTC).astimezone(KST) if value.tzinfo is None else value.astimezone(KST)

    @field_serializer("granted_score", when_used="json")
    def score_number(self, value):
        return float(value) if value is not None else None
