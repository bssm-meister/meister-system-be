from unittest.mock import AsyncMock, MagicMock

import pytest

from core.exceptions import AppException
from services.criteria_tree import load_criteria_tree


def row(item_id=1, config=None):
    return {"area_id": 1, "area_name": "전문기술역량", "ratio": 30, "area_max_score": 270,
            "item_id": item_id, "item_name": "자격증", "item_max_score": 50,
            "target_grade": 0, "scoring_type": 1, "requires_evidence": True, "rule_config": config}


def db(rows):
    conn, cur = MagicMock(), MagicMock()
    cur.execute = AsyncMock()
    cur.fetchall = AsyncMock(return_value=rows)
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)
    return conn


async def test_groups_items_and_preserves_rule_config():
    result = await load_criteria_tree(db([row(config='{"type":"FIXED","score":50}'),row(item_id=2)]), 2026, 2)
    assert len(result)==1 and len(result[0].items)==2
    assert result[0].items[0].rule_config == {"type":"FIXED","score":50}
    assert result[0].model_dump(mode="json")["ratio"] == 30
    assert result[0].items[0].assigned_teachers == []


async def test_empty_areas_and_empty_year_are_supported():
    result = await load_criteria_tree(db([row(item_id=None)]), 2026, None)
    assert len(result)==1 and result[0].items == []
    assert await load_criteria_tree(db([]), None, None) == []


@pytest.mark.parametrize("config", ['invalid','[]','"text"'])
async def test_invalid_database_rule_is_not_silently_discarded(config):
    with pytest.raises(AppException):
        await load_criteria_tree(db([row(config=config)]), 2026, 2)
