from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field, field_serializer


class AssignedTeacherView(BaseModel):
    teacher_id: int
    name: str


class CriteriaTreeItem(BaseModel):
    item_id: int
    name: str | None
    max_score: Decimal | None
    target_grade: int | None
    scoring_type: int
    requires_evidence: bool
    is_active: bool = True
    rule_config: dict[str, Any] | None
    assigned_teachers: list[AssignedTeacherView] = Field(default_factory=list)

    @field_serializer("max_score", when_used="json")
    def score_number(self, value):
        return float(value) if value is not None else None


class CriteriaTreeArea(BaseModel):
    area_id: int
    area_name: str
    ratio: Decimal | None
    max_score: Decimal
    items: list[CriteriaTreeItem] = Field(default_factory=list)

    @field_serializer("ratio", "max_score", when_used="json")
    def number(self, value):
        return float(value) if value is not None else None
