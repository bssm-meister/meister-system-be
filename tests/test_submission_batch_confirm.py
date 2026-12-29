from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from core.exceptions import AppException
from routers import submission_batch_confirm as route


def test_duplicate_submission_ids_are_rejected():
    with pytest.raises(ValidationError):
        route.BatchConfirm(entries=[
            {"submission_id": 1, "score": "10", "version": 1},
            {"submission_id": 1, "score": "11", "version": 1},
        ])


async def test_missing_submission_rolls_back_whole_batch(monkeypatch):
    monkeypatch.setattr(route, "check_rate_limit", AsyncMock())
    cur, conn = AsyncMock(), MagicMock()
    conn.autocommit = AsyncMock()
    conn.rollback = AsyncMock()
    conn.commit = AsyncMock()
    conn.cursor.return_value.__aenter__.return_value = cur
    cur.fetchone.return_value = None
    actor = MagicMock(uuid="admin")
    body = route.BatchConfirm(entries=[route.ConfirmationEntry(submission_id=1, score=Decimal(5), version=1)])
    with pytest.raises(AppException):
        await route.batch_confirm(body, None, actor, conn, None)
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


@pytest.mark.parametrize("entry, outer", [
    ({"submission_id": 1, "score": "5", "version": 1, "role": "admin"}, {}),
    ({"submission_id": 1, "score": "5", "version": 1}, {"role": "admin"}),
])
def test_unknown_fields_are_rejected(entry, outer):
    with pytest.raises(ValidationError):
        route.BatchConfirm(entries=[entry], **outer)
