from typing import Literal

from pydantic import BaseModel


class AnnualAreaScore(BaseModel):
    area_id: int
    name: str
    ratio: float
    score: float
    max_score: float
    grade: str
    status: str
    pending_count: int


class AnnualCertificationStatus(BaseModel):
    year: int
    grade: int
    class_no: int
    number: int
    total_score: float
    max_possible_score: float
    cert_status: Literal["달성", "미달성", "검토중"]
    is_all_s: bool
    can_print_evaluation: bool
    unmet_areas: list[str]
    pending_count: int
    merit_total: float
    demerit_total: float
    net_point_total: float
    volunteer_hours: float
    areas: list[AnnualAreaScore]
