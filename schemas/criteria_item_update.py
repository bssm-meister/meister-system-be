from decimal import Decimal

from pydantic import Field, JsonValue, StrictInt, model_validator

from schemas.common import StrictBaseModel
from services.calculator import SCORING_TYPE_NAMES, _resolve_rule_type


class CriteriaItemUpdate(StrictBaseModel):
    area_id: StrictInt | None = Field(default=None, ge=1, le=2147483647)
    name: str | None = Field(default=None, min_length=1, max_length=100, pattern=r"\S")
    max_score: Decimal | None = Field(default=None, ge=0, le=999.99, max_digits=5, decimal_places=2)
    scoring_type: StrictInt | str | None = None
    rule_config: dict[str, JsonValue] | None = None
    is_active: bool | None = Field(default=None, strict=True)

    @model_validator(mode="after")
    def validate_fields(self):
        if not self.model_fields_set or any(
            getattr(self, field) is None for field in self.model_fields_set - {"rule_config"}
        ):
            raise ValueError("수정 필드가 필요하며 점수·이름·활성 여부에는 NULL을 사용할 수 없습니다.")
        value = self.scoring_type
        if value is not None:
            if isinstance(value, str):
                rule_type = _resolve_rule_type({"type": value}, None)
                value = next((code for code, name in SCORING_TYPE_NAMES.items() if name == rule_type), None)
            if value not in SCORING_TYPE_NAMES:
                raise ValueError("배점 방식 코드가 올바르지 않습니다.")
            self.scoring_type = value
        return self


class CriteriaItemUpdated(StrictBaseModel):
    item_id: int
    area_id: int
    name: str | None
    max_score: float | None
    scoring_type: str
    rule_config: dict[str, JsonValue] | None
    is_active: bool
