from decimal import Decimal
from typing import Literal

from pydantic import Field

from schemas.common import StrictBaseModel


class SubmissionApproval(StrictBaseModel):
    score: Decimal = Field(ge=0, le=999.99, max_digits=5, decimal_places=2)
    comment: str | None = Field(default=None, max_length=5000)
    version: int = Field(ge=1, le=2147483646, strict=True)


class StudentApprovalTotals(StrictBaseModel):
    student_id: int
    total_score: float
    area_score: float


class SubmissionApprovalView(StrictBaseModel):
    submission_id: int
    status: Literal["인정완료"] = "인정완료"
    status_code: Literal[3] = 3
    approval_stage: Literal["TEACHER_CONFIRMED"] = "TEACHER_CONFIRMED"
    granted_score: float
    student_totals: StudentApprovalTotals
    version: int
