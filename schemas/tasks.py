from typing import Annotated, Literal

from pydantic import Field, StrictBool

from schemas.auth import StorageGcRequest
from schemas.common import StrictBaseModel
from schemas.promotions import RosterRequest
from schemas.school import NeisSync, Recalculate
from schemas.volunteer_imports import ImportConfirm
from schemas.years import Year


class AccountUpload(StrictBaseModel):
    file_base64: str = Field(min_length=4, max_length=2000000)
    target_year: Year | None = None


class ExcelTask(StrictBaseModel):
    task_type: Literal["EXCEL_UPLOAD"]
    payload: AccountUpload | ImportConfirm


class NeisTask(StrictBaseModel):
    task_type: Literal["NEIS_SYNC"]
    payload: NeisSync


class ScoreTask(StrictBaseModel):
    task_type: Literal["SCORE_RECALCULATE"]
    payload: Recalculate


class PromotionTask(StrictBaseModel):
    task_type: Literal["ANNUAL_PROMOTION"]
    payload: RosterRequest


class CleanupOptions(StorageGcRequest):
    dry_run: StrictBool = True


class StorageTask(StrictBaseModel):
    task_type: Literal["STORAGE_GC"]
    payload: CleanupOptions = Field(default_factory=CleanupOptions)


Task = Annotated[ExcelTask | NeisTask | ScoreTask | PromotionTask | StorageTask, Field(discriminator="task_type")]


class CreatedTask(StrictBaseModel):
    task_id: str
    task_type: str
    status: Literal["QUEUED"]
    created_at: str


class TaskInfo(StrictBaseModel):
    task_id: str
    task_type: str
    status: Literal["QUEUED", "PROCESSING", "COMPLETED", "FAILED"]
    progress_pct: float
    total_items: int
    processed_items: int
    error_count: int
    started_at: str | None
