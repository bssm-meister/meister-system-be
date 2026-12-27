from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import AliasChoices, Field

from schemas.common import StrictBaseModel


class DirectGrant(StrictBaseModel):
    student_id: int = Field(ge=1, le=2147483647, strict=True)
    item_id: int = Field(ge=1, le=2147483647, strict=True)
    score: Decimal = Field(ge=0, le=999.99, max_digits=5, decimal_places=2)
    content: str | None = Field(default=None, max_length=200)
    activity_date: date | None = Field(
        default=None, validation_alias=AliasChoices("activity_date", "activityDate")
    )


class DirectGrantView(StrictBaseModel):
    submission_id: int
    student_id: int
    status_code: Literal[3] = 3
    approval_stage: Literal["TEACHER_CONFIRMED"] = "TEACHER_CONFIRMED"
    score: float
