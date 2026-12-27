from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.exceptions import AppException, ErrorCode
from schemas.submission_appeal_review import AppealReview
from services import submission_appeal_review as service


@pytest.mark.parametrize(("history", "expected"), [
    ({"old_status_code": 3, "old_score": 40}, 3),
    ({"old_status_code": 4, "old_score": None}, 4),
    (None, None),
])
async def test_rejection_restores_only_recorded_prior_state(monkeypatch, history, expected):
    conn, cur = MagicMock(), AsyncMock()
    conn.cursor.return_value.__aenter__.return_value = cur
    conn.autocommit, conn.rollback, conn.commit = AsyncMock(), AsyncMock(), AsyncMock()
    cur.rowcount = 1
    cur.fetchone.side_effect = [
        {"year_id": 1}, {"status": "ACTIVE"},
        {"status_code": 6, "version": 2, "activity_grade": 2, "activity_date": None, "max_score": 50,
         "approval_stage": "TEACHER_CONFIRMED" if expected == 3 else "REJECTED", "granted_score": 40},
        history,
    ]
    monkeypatch.setattr(service, "authorize_submission_access", AsyncMock())
    monkeypatch.setattr(service, "record_audit_log", AsyncMock())
    monkeypatch.setattr(service, "get_client_ip", lambda request: None)
    body = AppealReview(decision="REJECT", comment="기각", version=2)
    actor = SimpleNamespace(uuid="test", teachers_id=1)
    if expected is None:
        with pytest.raises(AppException) as error:
            await service.review_appeal(conn, actor, 1, body, None)
        assert error.value.error_code == ErrorCode.CONFLICT
        conn.rollback.assert_awaited_once()
        conn.commit.assert_not_awaited()
    else:
        result = await service.review_appeal(conn, actor, 1, body, None)
        assert result.status_code == expected and result.granted_score == history["old_score"]
        conn.commit.assert_awaited_once()
