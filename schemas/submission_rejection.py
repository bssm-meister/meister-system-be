from typing import Literal

from pydantic import Field

from schemas.common import StrictBaseModel


class SubmissionRejection(StrictBaseModel):
    status_code: Literal[4, 5]
    comment: str = Field(min_length=1, max_length=5000, pattern=r"\S")
    version: int = Field(ge=1, le=2147483646, strict=True)


class SubmissionRejectionView(StrictBaseModel):
    submission_id: int
    status: str
    status_code: Literal[4, 5]
    approval_stage: Literal["REJECTED"] = "REJECTED"
    teacher_comment: str
    version: int
