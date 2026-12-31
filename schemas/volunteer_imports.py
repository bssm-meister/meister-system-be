"""표준 1365/NEIS 교환 템플릿. 학번(또는 학년·반·번호)+이름 교차 검증, 이메일 보조 매칭을 수행합니다."""

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from core.name_utils import parse_student_number, strip_homonym_suffix
from schemas.common import StrictBaseModel
from schemas.volunteer_actions import VerifiedExceptions
from schemas.volunteer_plans import Content, Organization, Title

SourceType = Literal["1365", "NEIS"]


class ImportRow(VerifiedExceptions):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    student_number: Annotated[str, StringConstraints(strip_whitespace=True, min_length=4, max_length=5)] | None = None
    grade: Annotated[int, Field(ge=1, le=3)] | None = None
    class_no: Annotated[int, Field(ge=1, le=99)] | None = None
    number: Annotated[int, Field(ge=1, le=999)] | None = None
    email: Annotated[str, StringConstraints(strip_whitespace=True, max_length=255)] | None = None
    confirmation_number: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    title: Title
    organization: Organization
    activity_date: date
    approved_hours: Annotated[Decimal, Field(gt=0, le=8, multiple_of=Decimal("0.5"), allow_inf_nan=False)]

    @model_validator(mode="after")
    def resolve_identity(self):
        cleaned = strip_homonym_suffix(self.name)
        if not cleaned:
            raise ValueError("학생 이름이 필요합니다.")
        self.name = cleaned
        if self.email is not None:
            self.email = self.email.strip().lower() or None
        if self.student_number is not None:
            parsed = parse_student_number(self.student_number)
            if parsed is None:
                raise ValueError("학번 형식을 확인하세요.")
            pg, pc, pn = parsed
            if (
                (self.grade is not None and self.grade != pg)
                or (self.class_no is not None and self.class_no != pc)
                or (self.number is not None and self.number != pn)
            ):
                raise ValueError("학번과 학년·반·번호가 일치하지 않습니다.")
            self.grade, self.class_no, self.number = parsed
        if self.grade is None or self.class_no is None or self.number is None:
            raise ValueError("학번 또는 학년·반·번호가 모두 필요합니다.")
        return self


class NeisVolunteerRow(StrictBaseModel):
    grade: int = Field(ge=1, le=3)
    class_no: int = Field(ge=1, le=99)
    number: int = Field(ge=1, le=999)
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    confirmation_number: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    title: Title
    organization: Organization
    location_type: Literal["INSCHOOL", "OUTSCHOOL"]
    start_date: date
    activity_date: date
    approved_hours: Annotated[Decimal, Field(gt=0, le=Decimal("999.5"), multiple_of=Decimal("0.5"), allow_inf_nan=False)]
    activity_content: Content
    is_range: bool = False


class ImportErrorRow(StrictBaseModel):
    row: int
    reason: str


class ImportPreview(StrictBaseModel):
    preview_token: str
    total_rows: int
    valid_rows_count: int
    error_rows_count: int
    errors: list[ImportErrorRow]
    expires_in: int = 600


class ImportConfirm(StrictBaseModel):
    preview_token: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
    skip_errors: bool = False


class ImportResult(StrictBaseModel):
    applied_count: int
