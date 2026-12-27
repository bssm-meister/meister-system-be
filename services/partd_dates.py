from datetime import date, datetime

from schemas.common import KST


def kst_today() -> date:
    return datetime.now(KST).date()
