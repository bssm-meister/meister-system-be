from decimal import Decimal
from typing import Literal

from pydantic import Field, model_validator

from schemas.common import StrictBaseModel


class AttendancePreviewItem(StrictBaseModel):
    row_number: int
    student_id: int
    student_uid: str
    grade: int
    class_no: int
    number: int
    name: str
    school_days: int
    absence_illness: int
    absence_unexcused: int
    absence_other: int
    tardy_illness: int
    tardy_unexcused: int
    tardy_other: int
    early_leave_illness: int
    early_leave_unexcused: int
    early_leave_other: int
    result_illness: int
    result_unexcused: int
    result_other: int
    remarks: str | None = None


class AttendanceUnmatchedItem(StrictBaseModel):
    row_number: int
    grade: int
    class_no: int
    number: int
    name: str
    reason: str


class AttendancePreview(StrictBaseModel):
    preview_token: str
    year: int
    semester: Literal[1, 2]
    grade: int
    class_no: int
    total_students: int
    matched_count: int
    unmatched_count: int
    items: list[AttendancePreviewItem]
    unmatched: list[AttendanceUnmatchedItem]


class AttendanceConfirm(StrictBaseModel):
    preview_token: str = Field(min_length=16, max_length=128)
    item_id: int | None = Field(default=None, gt=0, le=2147483647)
    score_mode: Literal["NONE", "PERFECT_OR_DEDUCT"] = "NONE"
    perfect_score: Decimal | None = Field(default=None, ge=0, le=999.99, max_digits=5, decimal_places=2)
    unexcused_absence_penalty: Decimal = Field(
        default=Decimal(0), ge=0, le=999.99, max_digits=5, decimal_places=2
    )
    unexcused_late_penalty: Decimal = Field(
        default=Decimal(0), ge=0, le=999.99, max_digits=5, decimal_places=2
    )
    unexcused_early_leave_penalty: Decimal | None = Field(
        default=None, ge=0, le=999.99, max_digits=5, decimal_places=2
    )
    unexcused_result_penalty: Decimal | None = Field(
        default=None, ge=0, le=999.99, max_digits=5, decimal_places=2
    )

    @model_validator(mode="after")
    def validate_grant_options(self):
        if self.score_mode == "PERFECT_OR_DEDUCT" and (self.item_id is None or self.perfect_score is None):
            raise ValueError("PERFECT_OR_DEDUCT 모드에서는 item_id와 perfect_score가 필요합니다.")
        return self


class AttendanceGrantError(StrictBaseModel):
    student_id: int
    reason: str


class AttendanceConfirmResult(StrictBaseModel):
    year: int
    semester: Literal[1, 2]
    saved_count: int
    granted_count: int = 0
    grant_failed_count: int = 0
    grant_errors: list[AttendanceGrantError] = Field(default_factory=list)


class AttendanceRecordView(StrictBaseModel):
    attendance_id: int
    student_id: int
    student_uid: str
    student_name: str
    year: int
    semester: int
    grade: int
    class_no: int
    number: int
    school_days: int
    absence_illness: int
    absence_unexcused: int
    absence_other: int
    tardy_illness: int
    tardy_unexcused: int
    tardy_other: int
    early_leave_illness: int
    early_leave_unexcused: int
    early_leave_other: int
    result_illness: int
    result_unexcused: int
    result_other: int
    remarks: str | None = None
    updated_at: str | None = None


class GradeSubjectInfo(StrictBaseModel):
    name: str
    credits: int
    has_rank_grade: bool


class GradeSubjectScore(StrictBaseModel):
    name: str
    raw_score: float | None = None
    achievement: str | None = None
    rank_grade: int | None = None
    rank: int | None = None
    enrolled_count: int | None = None


class GradePreviewItem(StrictBaseModel):
    student_id: int
    student_uid: str
    grade: int
    class_no: int
    number: int
    name: str
    has_scores: bool
    scores: list[GradeSubjectScore]


class GradeUnmatchedItem(StrictBaseModel):
    grade: int
    class_no: int
    number: int
    name: str
    reason: str


class GradePreview(StrictBaseModel):
    preview_token: str
    year: int
    detected_year: int | None = None
    detected_semester: int | None = None
    grade: int
    class_no: int
    subjects: list[GradeSubjectInfo]
    total_students: int
    scored_students: int
    empty_students: int = 0
    matched_count: int
    unmatched_count: int
    items: list[GradePreviewItem]
    unmatched: list[GradeUnmatchedItem]


class GradeImportConfirm(StrictBaseModel):
    preview_token: str = Field(min_length=16, max_length=128)
    item_id: int = Field(gt=0, le=2147483647)
    metric: Literal["RAW_AVG", "RAW_WEIGHTED_AVG", "SUBJECT_RAW", "ACHIEVEMENT", "RANK_GRADE"]
    selected_subjects: list[str] = Field(min_length=1)
    scale_to_max: bool = False
    achievement_scores: dict[Literal["A", "B", "C", "D", "E"], Decimal] | None = None
    achievement_aggregation: Literal["AVG", "SUM"] = "AVG"
    rank_grade_scores: dict[str, Decimal] | None = None
    rank_grade_aggregation: Literal["AVG", "SUM"] = "AVG"

    @model_validator(mode="after")
    def validate_grade_config(self):
        cleaned = [s.strip() for s in self.selected_subjects]
        if any(not s for s in cleaned):
            raise ValueError("과목명은 비어 있을 수 없습니다.")
        if len(set(cleaned)) != len(cleaned):
            raise ValueError("선택한 과목 목록에 중복이 있습니다.")
        self.selected_subjects = cleaned

        if self.metric == "SUBJECT_RAW" and len(self.selected_subjects) != 1:
            raise ValueError("SUBJECT_RAW 모드에서는 과목을 정확히 1개만 선택해야 합니다.")

        if self.metric == "ACHIEVEMENT" and not self.achievement_scores:
            raise ValueError("ACHIEVEMENT 모드에서는 achievement_scores가 필요합니다.")
        if self.achievement_scores is not None:
            for grade_key, score in self.achievement_scores.items():
                if not score.is_finite() or score < 0:
                    raise ValueError(f"성취도 {grade_key}의 점수가 올바르지 않습니다.")

        if self.metric == "RANK_GRADE" and not self.rank_grade_scores:
            raise ValueError("RANK_GRADE 모드에서는 rank_grade_scores가 필요합니다.")
        if self.rank_grade_scores is not None:
            valid_ranks = {str(i) for i in range(1, 10)}
            for rank_key, score in self.rank_grade_scores.items():
                if rank_key not in valid_ranks:
                    raise ValueError("석차등급 키는 '1'~'9' 문자열이어야 합니다.")
                if not score.is_finite() or score < 0:
                    raise ValueError(f"석차등급 {rank_key}의 점수가 올바르지 않습니다.")
        return self


class GradeImportError(StrictBaseModel):
    student_id: int
    student_name: str | None = None
    reason: str


class GradeImportResult(StrictBaseModel):
    batch_id: int
    year: int
    item_id: int
    metric: str
    total_rows: int
    success_count: int
    skipped_count: int
    failed_count: int
    errors: list[GradeImportError] = Field(default_factory=list)
