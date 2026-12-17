from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field, field_serializer, model_validator

from schemas.common import StrictBaseModel

Year = Annotated[int, Field(ge=1000, le=9998)]
Grade = Annotated[int, Field(ge=0, le=3)]
Percent = Annotated[Decimal, Field(ge=0, le=100, decimal_places=2)]


class ThresholdInput(StrictBaseModel):
    area_id: int = Field(gt=0)
    grade: Grade
    area_name: str | None = Field(default=None, max_length=60)
    s_threshold_pct: Percent
    a_threshold_pct: Percent
    b_threshold_pct: Percent



class Threshold(ThresholdInput):
    s_min_score: Decimal | None = None
    a_min_score: Decimal | None = None
    b_min_score: Decimal | None = None

    @field_serializer("s_threshold_pct", "a_threshold_pct", "b_threshold_pct",
                      "s_min_score", "a_min_score", "b_min_score", when_used="json")
    def percent_number(self, value: Decimal | None) -> float | None:
        return float(value) if value is not None else None


class Level(StrictBaseModel):
    area_id: int = Field(gt=0)
    grade_level: Literal["S", "A", "B"]
    min_score: Percent
    max_score: Percent | None = None


class ThresholdSaveResult(StrictBaseModel):
    year: Year
    grade: Grade | None
    saved_count: int
    updated_at: str


class ThresholdDeleteResult(StrictBaseModel):
    year: Year
    grade: Grade
    area_id: int


class ThresholdBatch(StrictBaseModel):
    year: Year
    grade: Grade | None = None
    thresholds: list[ThresholdInput] | list[Level] = Field(min_length=1, max_length=150)

    def grouped(self):
        result = {}
        for row in self.thresholds:
            if isinstance(row, ThresholdInput):
                if self.grade is not None and self.grade != row.grade:
                    raise ValueError("학년 불일치")
                key = (row.area_id, row.grade)
                if key in result:
                    raise ValueError("영역 중복")
                result[key] = dict(zip("SAB", (row.s_threshold_pct, row.a_threshold_pct, row.b_threshold_pct)))
            else:
                if self.grade is None:
                    raise ValueError("학년 누락")
                levels = result.setdefault((row.area_id, self.grade), {})
                if row.grade_level in levels:
                    raise ValueError("급간 중복")
                levels[row.grade_level] = row.min_score
        return result

    @model_validator(mode="after")
    def validate_ranges(self):
        grouped = self.grouped()
        for levels in grouped.values():
            if len(levels) != 3 or not levels["S"] > levels["A"] > levels["B"]:
                raise ValueError("S > A > B 순서로 세 급간이 모두 필요합니다.")
        for row in self.thresholds:
            if isinstance(row, Level) and row.max_score is not None:
                levels = grouped[row.area_id, self.grade]
                upper = {"S": 101, "A": levels["S"], "B": levels["A"]}[row.grade_level]
                if not row.min_score <= row.max_score < upper:
                    raise ValueError("급간 상한이 잘못되었습니다.")
        return self
