from typing import Annotated, Literal

from pydantic import Field

from schemas.common import StrictBaseModel
from schemas.school import ClassNumber, Grade
from schemas.years import Year

Identifier = Annotated[int, Field(ge=1, le=2147483647)]


class Classification(StrictBaseModel):
    detail: str = Field(min_length=1, max_length=200, pattern=r"\S")
    description: str = Field(default="", max_length=3000)


class Recommendation(StrictBaseModel):
    student_id: Identifier


class Chat(StrictBaseModel):
    message: str = Field(min_length=1, max_length=2000, pattern=r"\S")
    conversation_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{1,64}$")


class ClassChat(Chat):
    grade: Grade
    class_no: ClassNumber


class ReviewDraft(StrictBaseModel):
    submission_id: Identifier


class AnomalyAudit(StrictBaseModel):
    year: Year
    threshold: float = Field(default=0.8, ge=0, le=1, allow_inf_nan=False)
    limit: int = Field(default=50, ge=1, le=200)


class Analysis(StrictBaseModel):
    analysis_source: str
    fallback_used: bool


class Classified(Analysis):
    recommended_area_id: int | None
    recommended_area_name: str | None
    recommended_item_id: int | None
    recommended_item_name: str | None
    confidence: float
    reason: str


class Activity(StrictBaseModel):
    area_name: str
    item_name: str
    estimated_score: float
    guide: str


class Suggestions(Analysis):
    student_id: int
    unmet_areas: list[str]
    recommendations: list[Activity]


class Reply(Analysis):
    conversation_id: str
    reply: str


class RiskStudent(StrictBaseModel):
    student_id: int
    name: str
    hours: float


class ClassReply(Reply):
    at_risk_students: list[RiskStudent]


class Draft(Analysis):
    submission_id: int
    recommended_status: str
    recommended_score: float
    teacher_comment_draft: str
    guideline_summary: str


class Report(Analysis):
    status: Literal["COMPLETED"]
    year: int
    grade: int | None
    report_markdown: str


class Flag(StrictBaseModel):
    type: str
    submission_id: int | None
    student_name: str
    item_name: str | None
    reason: str
    reviewer_name: str | None
    confidence: float


class AuditResult(Analysis):
    year: int
    risk_score: float
    anomaly_count: int
    anomalies: list[Flag]
    audit_analysis: str
