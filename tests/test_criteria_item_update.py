from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.exceptions import AppException, ErrorCode
from schemas.criteria_item_update import CriteriaItemUpdate
from services.criteria_item_update import update_criteria_item


async def test_existing_accepted_attempt_prevents_rewriting_score_rules():
    conn, cur = MagicMock(), AsyncMock()
    conn.cursor.return_value.__aenter__.return_value = cur
    conn.autocommit = AsyncMock()
    conn.rollback = AsyncMock()
    conn.commit = AsyncMock()
    cur.fetchone.side_effect = [
        {"year_id": 1, "area_id": 2}, {"status": "ACTIVE"}, {"max_score": 90},
        {"item_id": 3, "area_id": 2, "name": "자격증", "is_temporary": False, "rule_config": None,
         "scoring_type": 1, "is_active": True, "max_score": 50},
        {"submission_id": 4},
    ]
    with pytest.raises(AppException) as error:
        await update_criteria_item(conn, SimpleNamespace(), 3, CriteriaItemUpdate(max_score=25), None)
    assert error.value.error_code == ErrorCode.CONFLICT
    conn.commit.assert_not_awaited()
    conn.rollback.assert_awaited_once()
