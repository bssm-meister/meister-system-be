from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field, field_serializer, model_validator

from schemas.common import StrictBaseModel

Year = Annotated[int, Field(ge=1000, le=9998)]
Grade = Annotated[int, Field(ge=0, le=3)]
Percent = Annotated[Decimal, Field(ge=0, le=100, decimal_places=2)]
RawScore = Annotated[Decimal, Field(ge=0, le=9999.99, decimal_places=2)]
ThresholdMode = Literal["PERCENT", "RAW_SCORE"]


class ThresholdInput(StrictBaseModel):
    area_id: int = Field(gt=0)
    grade: Grade
    area_name: str | None = Field(default=None, max_length=60)
    s_threshold_pct: Percent | None = None
    a_threshold_pct: Percent | None = None
    b_threshold_pct: Percent | None = None
    s_min_score: RawScore | None = None
    a_min_score: RawScore | None = None
    b_min_score: RawScore | None = None
    mode: ThresholdMode | None = None


class Threshold(StrictBaseModel):
    area_id: int = Field(gt=0)
    grade: Grade
    area_name: str | None = Field(default=None, max_length=60)
    s_threshold_pct: Percent
    a_threshold_pct: Percent
    b_threshold_pct: Percent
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
    mode: ThresholdMode = "PERCENT"
    thresholds: list[ThresholdInput] | list[Level] = Field(min_length=1, max_length=150)

    def _row_mode(self, row: ThresholdInput) -> ThresholdMode:
        pct_vals = (row.s_threshold_pct, row.a_threshold_pct, row.b_threshold_pct)
        raw_vals = (row.s_min_score, row.a_min_score, row.b_min_score)
        has_any_pct = any(v is not None for v in pct_vals)
        has_all_pct = all(v is not None for v in pct_vals)
        has_any_raw = any(v is not None for v in raw_vals)
        has_all_raw = all(v is not None for v in raw_vals)

        if row.mode is not None:
            if self.mode == "RAW_SCORE" and row.mode != "RAW_SCORE":
                raise ValueError("배치 mode와 행 mode가 일치하지 않습니다.")
            effective: ThresholdMode = row.mode
        elif self.mode == "RAW_SCORE":
            effective = "RAW_SCORE"
        elif has_any_raw:
            if "mode" in self.model_fields_set and self.mode == "PERCENT":
                raise ValueError("PERCENT 모드에서는 원점수(*_min_score)를 지정할 수 없습니다.")
            effective = "RAW_SCORE"
        else:
            effective = "PERCENT"

        if effective == "RAW_SCORE":
            if has_any_pct:
                raise ValueError("RAW_SCORE 모드에서는 백분율(*_threshold_pct)을 함께 지정할 수 없습니다.")
            if not has_all_raw:
                raise ValueError("RAW_SCORE 모드에서는 s_min_score, a_min_score, b_min_score가 모두 필요합니다.")
        else:
            if has_any_raw:
                raise ValueError("PERCENT 모드에서는 원점수(*_min_score)를 지정할 수 없습니다.")
            if not has_all_pct:
                raise ValueError("PERCENT 모드에서는 s_threshold_pct, a_threshold_pct, b_threshold_pct가 모두 필요합니다.")
        return effective

    def row_modes(self) -> dict[tuple[int, int], ThresholdMode]:
        modes: dict[tuple[int, int], ThresholdMode] = {}
        for row in self.thresholds:
            if isinstance(row, ThresholdInput):
                modes[row.area_id, row.grade] = self._row_mode(row)
            else:
                if self.mode == "RAW_SCORE":
                    raise ValueError("RAW_SCORE 모드는 ThresholdInput 형식만 지원합니다.")
                if self.grade is None:
                    raise ValueError("학년 누락")
                modes[row.area_id, self.grade] = "PERCENT"
        return modes

    def grouped(self):
        result = {}
        for row in self.thresholds:
            if isinstance(row, ThresholdInput):
                if self.grade is not None and self.grade != row.grade:
                    raise ValueError("학년 불일치")
                key = (row.area_id, row.grade)
                if key in result:
                    raise ValueError("영역 중복")
                mode = self._row_mode(row)
                values = (
                    (row.s_min_score, row.a_min_score, row.b_min_score)
                    if mode == "RAW_SCORE"
                    else (row.s_threshold_pct, row.a_threshold_pct, row.b_threshold_pct)
                )
                result[key] = dict(zip("SAB", values))
            else:
                if self.mode == "RAW_SCORE":
                    raise ValueError("RAW_SCORE 모드는 ThresholdInput 형식만 지원합니다.")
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
