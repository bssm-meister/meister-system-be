from datetime import date
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter, field_validator, model_validator

from core.email import validate_email_format
from schemas.common import StrictBaseModel
from schemas.promotions import RosterRow
from schemas.years import Year

InviteRole = Literal["student", "teacher"]
Role = Literal["student", "teacher", "admin"]
TeacherPosition = Literal["정담임", "부담임", "일반교사"]
DelegatedPermission = Literal[
    "EXCEL_UPLOAD",
    "BATCH_CONFIRM",
    "COMMITTEE_DELIBERATE",
    "DEMERIT_ALERT_RECEIVER",
]


class Invitation(StrictBaseModel):
    role: InviteRole
    count: int = Field(ge=1, le=200)
    expires_days: int = Field(default=14, ge=1, le=365)
    memo: str | None = Field(default=None, max_length=255)


class Deactivate(StrictBaseModel):
    reason: str = Field(min_length=1, max_length=255, pattern=r"\S")


class AccountRow(StrictBaseModel):
    id: str = Field(min_length=3, max_length=50, pattern=r"^[A-Za-z0-9_.-]+$")
    name: str = Field(min_length=1, max_length=20)
    email: str = Field(max_length=255)

    @field_validator("email")
    @classmethod
    def email_format(cls, value):
        if not validate_email_format(value):
            raise ValueError("이메일 형식을 확인하세요.")
        return value.lower()


class StudentRow(AccountRow, RosterRow):
    admission_year: int | None = Field(default=None, ge=1900, le=9998)


def upload_schema(student):
    fields = {"file": {"type": "string", "format": "binary"}}
    if student:
        fields["target_year"] = TypeAdapter(Year).json_schema()
    return {
        "responses": {"413": {"description": "명단 파일 2 MiB 또는 multipart 요청 본문 한도 초과"}},
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {"schema": {"type": "object", "properties": fields, "required": list(fields)}}
            },
        }
    }


class Graduate(StrictBaseModel):
    student_id: int
    name: str
    graduated_at: date | None
    retention_until: date
    final_score: float | None
    cert_status: str | None
    is_retention_expired: bool


class Account(StrictBaseModel):
    uuid: str
    id: str
    name: str
    email: str | None
    role: Role
    is_deleted: bool
    must_change_password: bool
    grade: int | None
    class_no: int | None
    number: int | None
    position: str | None = None
    delegated_permissions: list[str] = Field(default_factory=list)
    created_at: str


class TeacherRoleUpdate(StrictBaseModel):
    year: Year | None = None
    position: TeacherPosition
    grade: Annotated[int, Field(ge=1, le=3)] | None = None
    class_no: Annotated[int, Field(ge=1, le=127)] | None = None
    delegated_permissions: list[DelegatedPermission] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_assignment(self) -> "TeacherRoleUpdate":
        if len(self.delegated_permissions) != len(set(self.delegated_permissions)):
            raise ValueError("중복된 위임 권한이 포함되어 있습니다.")
        if self.position == "일반교사":
            if self.grade is not None or self.class_no is not None:
                raise ValueError("일반교사는 학년과 반을 지정할 수 없습니다.")
        elif self.grade is None or self.class_no is None:
            raise ValueError("정담임/부담임은 학년과 반을 모두 지정해야 합니다.")
        return self


class TeacherRoleView(StrictBaseModel):
    user_uuid: str
    teacher_id: int
    year: int
    position: TeacherPosition
    grade: int | None
    class_no: int | None
    delegated_permissions: list[DelegatedPermission]
    updated_at: str


class UserPage(StrictBaseModel):
    total: int
    items: list[Account]


class Imported(StrictBaseModel):
    total_rows: int
    created_count: int
    failed_count: int


class StudentsImported(Imported):
    academic_records_created: int


class AccountState(StrictBaseModel):
    user_uuid: str
    is_deleted: bool
    updated_at: str


class Deactivated(AccountState):
    sessions_revoked: bool


class Issued(StrictBaseModel):
    code: str
    role: Role
    expires_at: str


class InvitationInfo(Issued):
    role_code: int
    max_uses: int
    used_count: int
    is_expired: bool
    created_at: str


class Revoked(StrictBaseModel):
    code: str
    revoked: bool


class Page(StrictBaseModel):
    page: int = Field(default=1, ge=1, le=10000)
    size: int = Field(default=20, ge=1, le=100)

    @property
    def offset(self):
        return (self.page - 1) * self.size
