from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Literal

from pydantic import Field, JsonValue, field_validator, model_validator

from schemas.common import StrictBaseModel
from schemas.criteria_item_creation import CreatedCriteriaItem, validate_rule_config
from schemas.years import Year


def is_designated_hourly_item(area_name: str | None, item_name: str | None) -> bool:
    """시간비례 누적(scoring_type=4)은 봉사시간 등 지정된 항목에만 허용합니다."""
    normalized_item = (item_name or "").strip()
    if not normalized_item:
        return False
    if "봉사" in normalized_item:
        return True
    normalized_area = (area_name or "").strip()
    return normalized_area == "인성/직업의식" and "봉사" in normalized_item


class GeneratedCriteriaItemDraft(StrictBaseModel):
    area_name: str = Field(min_length=1, max_length=100, pattern=r"\S")
    matched_area_id: int | None = Field(default=None, ge=1)
    name: str = Field(min_length=1, max_length=100, pattern=r"\S")
    target_grade: int = Field(default=0, ge=0, le=3, strict=True)
    max_score: Decimal = Field(ge=0, le=999.99, decimal_places=2, max_digits=5)
    scoring_type: Literal[1, 3, 4]
    requires_evidence: bool = Field(default=True, strict=True)
    rule_config: dict[str, JsonValue] = Field(default_factory=dict)
    group_name: str | None = Field(default=None, max_length=100)
    group_max_score: Decimal | None = Field(default=None, ge=0, le=999.99, decimal_places=2, max_digits=5)

    @field_validator("max_score", "group_max_score", mode="before")
    @classmethod
    def _coerce_max_score(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("배점 상한에 Boolean을 사용할 수 없습니다.")  # noqa: TRY004 -- Pydantic validates ValueError
        if isinstance(value, (int, float)):
            try:
                return Decimal(str(value))
            except InvalidOperation as exc:
                raise ValueError("배점 상한 수치가 올바르지 않습니다.") from exc
        return value

    @model_validator(mode="after")
    def _validate_scoring_and_rule(self) -> GeneratedCriteriaItemDraft:
        if self.scoring_type == 4 and not is_designated_hourly_item(self.area_name, self.name):
            raise ValueError("시간비례 누적(4)은 봉사시간 등 지정된 항목에만 사용할 수 있습니다.")
        validate_rule_config(self.rule_config, self.scoring_type)
        return self


class GeneratedCriteriaDraft(StrictBaseModel):
    year: int
    model: str
    extracted_pages: int
    items: list[GeneratedCriteriaItemDraft]
    warnings: list[str] = Field(default_factory=list)


class GeneratedCriteriaItemApply(StrictBaseModel):
    area_id: int = Field(ge=1, strict=True)
    area_name: str | None = Field(default=None, max_length=100)
    name: str = Field(min_length=1, max_length=100, pattern=r"\S")
    target_grade: int = Field(default=0, ge=0, le=3, strict=True)
    max_score: Decimal = Field(ge=0, le=999.99, decimal_places=2, max_digits=5)
    scoring_type: Literal[1, 3, 4]
    requires_evidence: bool = Field(default=True, strict=True)
    rule_config: dict[str, JsonValue] | None = None
    group_name: str | None = Field(default=None, max_length=100)
    group_max_score: Decimal | None = Field(default=None, ge=0, le=999.99, decimal_places=2, max_digits=5)
    is_active: bool = Field(default=True, strict=True)

    @field_validator("group_max_score", mode="before")
    @classmethod
    def _coerce_group_max_score(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("그룹 상한에 Boolean을 사용할 수 없습니다.")  # noqa: TRY004 -- Pydantic validates ValueError
        if isinstance(value, (int, float)):
            try:
                return Decimal(str(value))
            except InvalidOperation as exc:
                raise ValueError("그룹 상한 수치가 올바르지 않습니다.") from exc
        return value

    @model_validator(mode="after")
    def _validate_scoring_and_rule(self) -> GeneratedCriteriaItemApply:
        if self.scoring_type == 4 and not is_designated_hourly_item(self.area_name, self.name):
            raise ValueError("시간비례 누적(4)은 봉사시간 등 지정된 항목에만 사용할 수 있습니다.")
        if self.rule_config is not None:
            validate_rule_config(self.rule_config, self.scoring_type)
        return self


class ApplyGeneratedCriteriaRequest(StrictBaseModel):
    year: Year
    items: list[GeneratedCriteriaItemApply] = Field(min_length=1, max_length=100)


class ApplyGeneratedCriteriaResponse(StrictBaseModel):
    applied_count: int
    created_items: list[CreatedCriteriaItem]
