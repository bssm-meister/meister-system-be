from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field, StrictBool, model_validator

from schemas.common import StrictBaseModel

Year = Annotated[int, Field(ge=1000, le=9998)]
Status = Literal["ACTIVE", "GRACE_PERIOD", "CLOSED"]


class NewYear(StrictBaseModel):
    year: Year
    status: Status = "GRACE_PERIOD"


class ChangeYear(StrictBaseModel):
    status: Status
    is_activated: StrictBool | None = None

    @model_validator(mode="after")
    def consistent(self):
        if self.is_activated is not None and self.is_activated != (self.status == "ACTIVE"):
            raise ValueError("활성 여부와 상태가 일치해야 합니다.")
        return self


class YearView(NewYear):
    is_activated: bool
    created_at: datetime | None


class ChangedYear(NewYear):
    is_activated: bool
    updated_at: str


class DeletedYear(StrictBaseModel):
    year: Year
    deleted: bool = True
    deleted_at: str
