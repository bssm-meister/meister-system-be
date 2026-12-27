import json
from decimal import Decimal, InvalidOperation

from pydantic import Field, JsonValue, model_validator

from schemas.common import StrictBaseModel
from services.calculator import SCORING_TYPE_NAMES, _resolve_rule_type


def validate_rule_config(config, scoring_type):
    if len(json.dumps(config, ensure_ascii=False, allow_nan=False)) > 65536:
        raise ValueError("배점 규칙 JSON이 너무 큽니다.")
    rule_type = _resolve_rule_type(config, scoring_type)
    composite_types = {"BEST_WITH_BONUS", "SUM_CAP", "BEST_ONLY"}
    if rule_type != SCORING_TYPE_NAMES[scoring_type] and rule_type not in composite_types:
        raise ValueError("scoring_type과 rule_config.type이 일치하지 않습니다.")

    def number(value):
        if isinstance(value, bool):
            raise ValueError("배점 수치에 Boolean을 사용할 수 없습니다.")  # noqa: TRY004 -- Pydantic validates ValueError
        try:
            parsed = Decimal(str(value))
        except InvalidOperation as exc:
            raise ValueError("배점 수치가 올바르지 않습니다.") from exc
        if not parsed.is_finite() or parsed.copy_abs() > Decimal(1000000000):
            raise ValueError("배점 수치가 허용 범위를 벗어났습니다.")

    for key in ("score", "fixed_score", "base_score", "unit_score", "unit_rate", "score_per_count",
                "penalty_per_unit", "bonus", "max_score", "bonus_per_extra", "bonus_cap"):
        if config.get(key) is not None:
            number(config[key])
    for key in ("table", "brackets", "rubric"):
        if key in config:
            if not isinstance(config[key], list) or any(not isinstance(row, dict) for row in config[key]):
                raise ValueError("배점 구간·루브릭은 객체 목록이어야 합니다.")
            for row in config[key]:
                for column in ("min", "max", "min_value", "max_value", "score"):
                    if row.get(column) is not None:
                        number(row[column])
                lo, hi = row.get("min", row.get("min_value")), row.get("max", row.get("max_value"))
                if lo is not None and hi is not None and Decimal(str(lo)) > Decimal(str(hi)):
                    raise ValueError("배점 구간의 하한이 상한을 초과합니다.")
    for key in ("rates", "cutoffs", "scores", "weights"):
        if key in config:
            values = config[key]
            if key == "weights" and isinstance(values, dict):
                values = list(values.values())
            if not isinstance(values, list):
                raise ValueError("배점 계수는 수치 목록이어야 합니다.")
            for value in values:
                number(value)


class CriteriaItemCreate(StrictBaseModel):
    name: str = Field(min_length=1, max_length=100, pattern=r"\S")
    target_grade: int = Field(ge=0, le=3, strict=True)
    max_score: Decimal = Field(ge=0, le=999.99, decimal_places=2, max_digits=5)
    scoring_type: int = Field(ge=1, le=8, strict=True)
    requires_evidence: bool = Field(default=True, strict=True)
    rule_config: dict[str, JsonValue] | None = None
    is_active: bool = Field(default=True, strict=True)

    @model_validator(mode="after")
    def valid_rule(self):
        if self.rule_config is not None:
            validate_rule_config(self.rule_config, self.scoring_type)
        return self


class CreatedCriteriaItem(StrictBaseModel):
    item_id: int
    name: str
