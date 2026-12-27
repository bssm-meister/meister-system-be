from typing import Annotated

from pydantic import Field

from schemas.common import StrictBaseModel

Year = Annotated[int, Field(ge=1000, le=9998)]


class CopyResult(StrictBaseModel):
    target_year: int
    source_year: int
    copied_areas_count: int
    copied_items_count: int
    copied_teacher_mappings_count: int
    copied_thresholds_count: int
