from datetime import UTC, datetime
from typing import Literal

from pydantic import Field, field_validator

from schemas.common import KST, StrictBaseModel


class SubmissionAppeal(StrictBaseModel):
    appeal_reason: str = Field(min_length=1, max_length=5000, pattern=r"\S")
    version: int = Field(ge=1, le=2147483646, strict=True)


class SubmissionAppealView(StrictBaseModel):
    submission_id: int
    status: Literal["이의신청"] = "이의신청"
    status_code: Literal[6] = 6
    appeal_submitted_at: datetime
    version: int

    @field_validator("appeal_submitted_at", mode="after")
    @classmethod
    def kst_date(cls, value):
        return value.replace(tzinfo=UTC).astimezone(KST) if value.tzinfo is None else value.astimezone(KST)
