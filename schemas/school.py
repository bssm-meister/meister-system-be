from typing import Annotated, Literal

from pydantic import Field, StrictBool

from schemas.common import StrictBaseModel
from schemas.years import Year

Grade = Annotated[int, Field(ge=1, le=3)]
ClassNumber = Annotated[int, Field(ge=1, le=127)]
Format = Literal["xlsx", "pdf", "csv"]


class YearGrade(StrictBaseModel):
    year: Year
    grade: Grade | None = None


class Recalculate(YearGrade):
    fix_anomalies: StrictBool = False


class NeisSync(StrictBaseModel):
    year: Year
    grade: Grade
    class_no: ClassNumber | None = None
    dry_run: StrictBool = False
    roster_base64: str | None = Field(
        default=None,
        min_length=4,
        max_length=2000000,
        description="학교 제공 XLSX의 Base64 문자열. 생략하면 해당 학년도 서버 명렬을 사용하며 원본이 없으면 503을 반환합니다.",
    )


NeisDiffStatus = Literal["NEW", "CHANGED", "MISMATCH", "UNCHANGED"]


class NeisPreviewItem(StrictBaseModel):
    id: str
    email: str | None = None
    name: str
    grade: int
    class_no: int
    number: int
    status: NeisDiffStatus
    current_grade: int | None = None
    current_class_no: int | None = None
    current_number: int | None = None
    current_name: str | None = None
    reason: str | None = None


class NeisPreviewSummary(StrictBaseModel):
    total: int
    new_count: int
    changed_count: int
    mismatch_count: int
    unchanged_count: int


class NeisPreview(StrictBaseModel):
    year: int
    grade: int
    class_no: int | None = None
    roster_source: Literal["UPLOAD", "INBOX", "DB_ONLY"]
    summary: NeisPreviewSummary
    items: list[NeisPreviewItem]


class SchoolInfo(StrictBaseModel):
    school_code: str
    school_name: str
    office_code: str
    office_name: str
    established_date: str
    api_status: str


class SchoolClass(StrictBaseModel):
    year: int
    grade: int
    class_no: int
    class_name: str
    homeroom_teacher: str | None
    student_count: int


class Synced(StrictBaseModel):
    synced_count: int
    updated_students: int
    new_students: int
    dry_run: bool = False
    summary: NeisPreviewSummary | None = None
    items: list[NeisPreviewItem] | None = None


class RecordFile(StrictBaseModel):
    download_url: str
    expires_in: int
    ticket: str


class StatsFile(StrictBaseModel):
    download_url: str
    expires_in: int
    file_name: str
    download_ticket: str


class AreaStats(StrictBaseModel):
    area_name: str
    pass_rate: float


class Overview(StrictBaseModel):
    year: int
    total_students: int
    certifiable_count: int
    reviewing_count: int
    unmet_count: int
    area_stats: list[AreaStats]


class Recalculated(StrictBaseModel):
    recalculated_count: int
    fixed_anomalies_count: int
    elapsed_time_ms: int
