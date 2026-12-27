from datetime import date
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from pydantic import AliasChoices, Field, field_validator, model_validator

from schemas.common import StrictBaseModel

StudentId = Annotated[int, Field(strict=True, ge=1, le=2147483647)]


class BatchGrantEntry(StrictBaseModel):
    student_id: StudentId | None = Field(
        default=None, validation_alias=AliasChoices("student_id", "studentId")
    )
    student_uuid: UUID | None = Field(
        default=None, validation_alias=AliasChoices("student_uuid", "studentUuid")
    )
    score: Decimal = Field(ge=0, le=999.99, max_digits=5, decimal_places=2)
    content: str | None = Field(default=None, max_length=200, validation_alias=AliasChoices("content", "detail"))
    activity_date: date | None = Field(default=None, validation_alias=AliasChoices("activity_date", "activityDate"))
    comment: str | None = Field(default=None, max_length=5000)

    @model_validator(mode="after")
    def exactly_one_identifier(self):
        if bool(self.student_id) == bool(self.student_uuid):
            raise ValueError("student_id 또는 student_uuid 중 정확히 하나를 지정해야 합니다.")
        return self


class BatchGrant(StrictBaseModel):
    student_ids: list[StudentId] | None = Field(
        default=None, min_length=1, max_length=100, validation_alias=AliasChoices("student_ids", "studentIds")
    )
    item_id: StudentId = Field(validation_alias=AliasChoices("item_id", "itemId"))
    score: Decimal | None = Field(default=None, ge=0, le=999.99, max_digits=5, decimal_places=2)
    content: str | None = Field(default=None, max_length=200, validation_alias=AliasChoices("content", "detail"))
    activity_date: date | None = Field(default=None, validation_alias=AliasChoices("activity_date", "activityDate"))
    comment: str | None = Field(default=None, max_length=5000)
    entries: list[BatchGrantEntry] | None = Field(default=None, min_length=1, max_length=100)

    @field_validator("student_ids")
    @classmethod
    def unique_students(cls, student_ids):
        if student_ids is not None and len(set(student_ids)) != len(student_ids):
            raise ValueError("학생 ID 목록에 중복이 있습니다.")
        return student_ids

    @model_validator(mode="after")
    def validate_mode(self):
        has_entries = self.entries is not None
        has_legacy = self.student_ids is not None
        if has_entries == has_legacy:
            raise ValueError("student_ids 또는 entries 중 정확히 하나를 지정해야 합니다.")
        if has_legacy and self.score is None:
            raise ValueError("student_ids 모드에서는 score가 필수입니다.")
        if has_entries:
            seen_ids: set[int] = set()
            seen_uuids: set[UUID] = set()
            for entry in self.entries:
                if entry.student_id is not None:
                    if entry.student_id in seen_ids:
                        raise ValueError("entries 내 학생 ID에 중복이 있습니다.")
                    seen_ids.add(entry.student_id)
                if entry.student_uuid is not None:
                    if entry.student_uuid in seen_uuids:
                        raise ValueError("entries 내 학생 UUID에 중복이 있습니다.")
                    seen_uuids.add(entry.student_uuid)
        return self


class BatchGrantFailure(StrictBaseModel):
    student_id: int | None = None
    student_uuid: str | None = None
    code: str


class BatchGrantView(StrictBaseModel):
    registered_count: int
    failed_count: int
    failed_student_ids: list[int]
    failures: list[BatchGrantFailure]
