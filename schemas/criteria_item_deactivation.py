from datetime import datetime
from typing import Literal

from schemas.common import StrictBaseModel


class DeactivatedCriteriaItem(StrictBaseModel):
    item_id: int
    is_deleted: Literal[True] = True
    deleted_at: datetime
