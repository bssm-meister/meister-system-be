from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from schemas.submission_approval import SubmissionApproval
from services import submission_approval as service


async def test_approval_rolls_back_if_annual_aggregation_fails(monkeypatch):
    conn, cur = MagicMock(), AsyncMock()
    conn.cursor.return_value.__aenter__.return_value = cur
    conn.autocommit = AsyncMock()
    conn.rollback = AsyncMock()
    conn.commit = AsyncMock()
    cur.rowcount = 1
    cur.fetchone.side_effect = [
        {"year_id": 1}, {"year": 2026, "status": "ACTIVE"},
        {"student_id": 2, "status_code": 1, "granted_score": None, "version": 1, "activity_date": None,
         "data_source": "STUDENT_SUBMISSION", "approval_stage": "SUBMITTED", "activity_grade": 2,
         "area_id": 3, "max_score": 50},
    ]
    monkeypatch.setattr(service, "authorize_submission_access", AsyncMock())
    monkeypatch.setattr(service, "load_annual_status", AsyncMock(side_effect=RuntimeError("aggregation failed")))
    with pytest.raises(RuntimeError, match="aggregation failed"):
        await service.approve_submission(conn, SimpleNamespace(uuid="teacher", teachers_id=7), 8,
                                         SubmissionApproval(score=25, version=1), None)
    assert any("UPDATE submissions SET" in call.args[0] for call in cur.execute.await_args_list)
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()
