from typing import Annotated, Literal

from pydantic import Field, PositiveInt, model_validator

from schemas.common import StrictBaseModel
from schemas.years import Year

Grade = Annotated[int, Field(strict=True, ge=1, le=3)]
Seat = Annotated[int, Field(strict=True, ge=1, le=127)]
RosterToken = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")]


class Prepare(StrictBaseModel):
    source_year: Year
    target_year: Year

    @model_validator(mode="after")
    def consecutive(self):
        if self.target_year != self.source_year + 1:
            raise ValueError("바로 다음 학년도만 준비할 수 있습니다.")
        return self


class RosterRequest(StrictBaseModel):
    target_year: Year
    roster_token: RosterToken


class Review(StrictBaseModel):
    roster_token: RosterToken
    enrollment_status: Literal["ENROLLED", "LEAVE", "DROPOUT", "TRANSFERRED_OUT", "GRADUATED"]
    reason: str | None = Field(default=None, max_length=255)


class Assignment(StrictBaseModel):
    teacher_id: PositiveInt
    grade: Grade | None = None
    class_num: Seat | None = None
    position: Literal["정담임", "부담임", "일반교사"]
    delegated_permissions: list[
        Literal["EXCEL_UPLOAD", "BATCH_CONFIRM", "COMMITTEE_DELIBERATE", "DEMERIT_ALERT_RECEIVER"]
    ] = Field(default_factory=list, max_length=4)

    @model_validator(mode="after")
    def valid_scope(self):
        if self.position == "일반교사":
            if self.grade is not None or self.class_num is not None:
                raise ValueError("일반교사에게 담당 학급을 지정할 수 없습니다.")
        elif not self.grade or not self.class_num:
            raise ValueError("담임 배정에는 학년과 반이 필요합니다.")
        if len(set(self.delegated_permissions)) != len(self.delegated_permissions):
            raise ValueError("중복된 위임 권한입니다.")
        return self


class Reassign(StrictBaseModel):
    target_year: Year
    mappings: list[Assignment] = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def unique_assignments(self):
        slots = [(m.grade, m.class_num, m.position) for m in self.mappings if m.grade]
        if len(set(slots)) != len(slots) or len({m.teacher_id for m in self.mappings}) != len(self.mappings):
            raise ValueError("교사 또는 담임 직책이 중복되었습니다.")
        return self


class RosterRow(StrictBaseModel):
    student_uid: str = Field(min_length=1, max_length=30)
    grade: Grade
    class_no: Seat
    number: Seat
    department: str | None = Field(default=None, max_length=60)


class Prepared(StrictBaseModel):
    target_year: int
    status: Literal["GRACE_PERIOD"] = "GRACE_PERIOD"
    copied_items_count: int


class Uploaded(StrictBaseModel):
    roster_token: str
    parsed_students_count: int


class StudentView(StrictBaseModel):
    student_id: int | None
    name: str
    current_grade: int | None
    current_class: int | None
    new_grade: int | None
    new_class: int | None
    new_number: int | None
    status: str
    needs_review: bool
    retention_until: str | None = None


class Preview(StrictBaseModel):
    total_students: int
    normal_promoted_count: int
    graduates_count: int
    transferred_in_count: int
    transferred_out_count: int
    repeaters_count: int
    unmatched_count: int
    promotions: list[StudentView]


class Reviewed(StrictBaseModel):
    student_id: int
    enrollment_status: str
    reason: str | None


class Reassigned(StrictBaseModel):
    target_year: int
    reassigned_count: int


class Confirmed(StrictBaseModel):
    target_year: int
    promoted_count: int
    graduated_count: int
    academic_records_created: int
    executed_at: str
