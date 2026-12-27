from decimal import Decimal
from typing import Literal

from pydantic import AliasChoices, Field, field_validator, model_validator

from schemas.common import StrictBaseModel


class AppealReview(StrictBaseModel):
    decision: Literal["ACCEPTED", "REJECTED"]
    final_score: Decimal | None = Field(default=None, ge=0, le=999.99, max_digits=5, decimal_places=2,
                                      validation_alias=AliasChoices("final_score", "grantedScore"))
    review_comment: str = Field(min_length=1, max_length=5000, pattern=r"\S",
                                validation_alias=AliasChoices("review_comment", "comment"))
    version: int = Field(ge=1, le=2147483646, strict=True)

    @field_validator("decision", mode="before")
    @classmethod
    def normalize_decision(cls, value):
        return {"APPROVE": "ACCEPTED", "REJECT": "REJECTED"}.get(value, value) if isinstance(value, str) else value

    @model_validator(mode="after")
    def require_score_for_acceptance(self):
        if (self.final_score is not None) != (self.decision == "ACCEPTED"):
            raise ValueError("최종 점수는 인용 시에만 필요합니다.")
        return self


class AppealReviewView(StrictBaseModel):
    submission_id: int
    status: Literal["인정완료", "반려"]
    status_code: Literal[3, 4]
    approval_stage: str
    granted_score: float | None
    appeal_status: Literal["ACCEPTED", "REJECTED"]
    version: int
