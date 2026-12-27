from decimal import Decimal

from pydantic import Field, field_serializer

from schemas.common import StrictBaseModel


class SubmissionScoreUpdate(StrictBaseModel):
    score: Decimal = Field(ge=0, le=999.99, max_digits=5, decimal_places=2)
    reason: str = Field(min_length=1, max_length=5000, pattern=r"\S")
    version: int = Field(ge=1, le=2147483646, strict=True)


class SubmissionScoreView(StrictBaseModel):
    submission_id: int
    old_score: Decimal | None
    new_score: Decimal
    version: int

    @field_serializer("old_score", "new_score", when_used="json")
    def score_number(self, value):
        return float(value) if value is not None else None
