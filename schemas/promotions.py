from typing import Annotated, Literal

from pydantic import Field, PositiveInt, model_validator

from schemas.common import StrictBaseModel
from schemas.years import Year

Grade = Annotated[int, Field(strict=True, ge=1, le=3)]
Seat = Annotated[int, Field(strict=True, ge=1, le=127)]
RosterToken = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")]
DelegatedPermission = Literal["EXCEL_UPLOAD", "BATCH_CONFIRM", "COMMITTEE_DELIBERATE", "DEMERIT_ALERT_RECEIVER"]
ALL_DELEGATED_PERMISSIONS: tuple[DelegatedPermission, ...] = (
    "EXCEL_UPLOAD",
    "BATCH_CONFIRM",
    "COMMITTEE_DELIBERATE",
    "DEMERIT_ALERT_RECEIVER",
)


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
    next_grade: Grade | None = None
    next_class: Seat | None = None
    next_number: Seat | None = None

    @model_validator(mode="after")
    def valid_placement(self):
        fields = (self.next_grade, self.next_class, self.next_number)
        if any(f is not None for f in fields) and not all(f is not None for f in fields):
            raise ValueError("새 학년·반·번호는 모두 입력하거나 모두 비워 두세요.")
        if all(f is not None for f in fields) and self.enrollment_status != "ENROLLED":
            raise ValueError("재학(ENROLLED) 상태일 때만 새 학년·반·번호를 지정할 수 있습니다.")
        return self


class Assignment(StrictBaseModel):
    teacher_id: PositiveInt
    grade: Grade | None = None
    class_num: Seat | None = None
    position: Literal["정담임", "부담임", "일반교사"]
    delegated_permissions: list[DelegatedPermission] | None = Field(default=None, max_length=4)

    @model_validator(mode="after")
    def valid_scope(self):
        if self.position == "일반교사":
            if self.grade is not None or self.class_num is not None:
                raise ValueError("일반교사에게 담당 학급을 지정할 수 없습니다.")
        elif not self.grade or not self.class_num:
            raise ValueError("담임 배정에는 학년과 반이 필요합니다.")
        if self.delegated_permissions is not None:
            raise ValueError("담임·부담임 권한은 직책에 따라 자동 적용되므로 별도로 설정할 수 없습니다.")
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
    name: str = Field(min_length=1, max_length=20)
    current_grade: Grade | None = None
    current_class: Seat | None = None
    current_number: Seat | None = None
    student_number: str | None = Field(default=None, min_length=4, max_length=5)
    email: str | None = Field(default=None, max_length=255)
    grade: Grade
    class_no: Seat
    number: Seat
    department: str | None = Field(default=None, max_length=60)

    @model_validator(mode="after")
    def resolve_identity(self):
        from core.name_utils import parse_student_number, strip_homonym_suffix

        cleaned_name = strip_homonym_suffix(self.name)
        if not cleaned_name:
            raise ValueError("학생 이름이 필요합니다.")
        self.name = cleaned_name
        if self.email is not None:
            self.email = self.email.strip().lower() or None
        if self.student_number is not None:
            parsed = parse_student_number(self.student_number)
            if parsed is None:
                raise ValueError("학번 형식을 확인하세요.")
            pg, pc, pn = parsed
            if (
                (self.current_grade is not None and self.current_grade != pg)
                or (self.current_class is not None and self.current_class != pc)
                or (self.current_number is not None and self.current_number != pn)
            ):
                raise ValueError("학번과 현재 학년·반·번호가 일치하지 않습니다.")
            self.current_grade, self.current_class, self.current_number = pg, pc, pn
        if self.current_grade is None or self.current_class is None or self.current_number is None:
            raise ValueError("학번 또는 현재 학년·반·번호가 모두 필요합니다.")
        return self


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
    next_grade: int | None = None
    next_class: int | None = None
    next_number: int | None = None


class Reassigned(StrictBaseModel):
    target_year: int
    reassigned_count: int


class Confirmed(StrictBaseModel):
    target_year: int
    promoted_count: int
    graduated_count: int
    academic_records_created: int
    executed_at: str


class SourceRosterStudent(StrictBaseModel):
    student_id: int
    name: str
    email: str | None = None
    current_grade: int | None
    current_class: int | None
    current_number: int | None
    department: str | None = None
    enrollment_status: str


class SourceRosterResponse(StrictBaseModel):
    source_year: int
    target_year: int
    students: list[SourceRosterStudent]


class ConnectedAssignmentRow(StrictBaseModel):
    student_id: PositiveInt | None = None
    current_grade: Grade | None = None
    current_class: Seat | None = None
    current_number: Seat | None = None
    next_grade: Grade | None = None
    next_class: Seat | None = None
    next_number: Seat | None = None
    department: str | None = Field(default=None, max_length=60)
    action: Literal["PROMOTE", "RETAIN", "GRADUATE", "LEAVE", "TRANSFER_OUT", "DROP_OUT"] | None = None

    @model_validator(mode="after")
    def validate_fields(self):
        has_current_seat = (
            self.current_grade is not None
            and self.current_class is not None
            and self.current_number is not None
        )
        any_current_seat = (
            self.current_grade is not None
            or self.current_class is not None
            or self.current_number is not None
        )
        if any_current_seat and not has_current_seat:
            raise ValueError("현재 학년도 학년, 반, 번호를 모두 입력해야 합니다.")
        if self.student_id is None and not has_current_seat:
            raise ValueError("student_id 또는 현재 학년도 학년·반·번호가 필요합니다.")

        next_tuple = (self.next_grade, self.next_class, self.next_number)
        has_all_next = all(v is not None for v in next_tuple)
        has_any_next = any(v is not None for v in next_tuple)
        if has_any_next and not has_all_next:
            raise ValueError("다음 학년도 진급 학년, 반, 번호를 모두 입력해야 합니다.")
        if self.action in {"PROMOTE", "RETAIN"} and not has_all_next:
            raise ValueError("진급·유급 대상 학생은 다음 학년도 학년, 반, 번호를 모두 입력해야 합니다.")
        if self.action in {"GRADUATE", "LEAVE", "TRANSFER_OUT", "DROP_OUT"} and has_any_next:
            raise ValueError("졸업·휴학·전출·자퇴 학생에게는 다음 학년도 반편성을 지정할 수 없습니다.")
        return self


class ConnectedAssignmentsRequest(StrictBaseModel):
    target_year: Year
    entries: list[ConnectedAssignmentRow] = Field(min_length=1, max_length=5000)
