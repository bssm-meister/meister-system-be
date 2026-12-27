from decimal import Decimal

from pydantic import Field

from schemas.common import StrictBaseModel


class TemporaryItemCreate(StrictBaseModel):
    area_id: int = Field(gt=0, le=2147483647)
    name: str = Field(min_length=1, max_length=100, pattern=r"\S")
    max_score: Decimal = Field(gt=0, le=999.99, max_digits=5, decimal_places=2)
    target_grade: int | None = Field(default=None, ge=0, le=3)


class TemporaryItemView(StrictBaseModel):
    item_id: int
    area_id: int
    name: str
    max_score: float
    is_temporary: bool
    is_consumed: bool
    created_by_teacher_id: int
