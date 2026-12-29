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
        {"position": "정담임", "grade": 2, "class_no": 1},
        {"student_id": 2, "status_code": 1, "granted_score": None, "version": 1, "activity_date": None,
         "data_source": "STUDENT_SUBMISSION", "approval_stage": "SUBMITTED", "activity_grade": 2,
         "area_id": 3, "max_score": 50, "scope_grade": 2, "scope_class": 1},
    ]
    monkeypatch.setattr(service, "authorize_submission_access", AsyncMock())
    monkeypatch.setattr(service, "load_annual_status", AsyncMock(side_effect=RuntimeError("aggregation failed")))
    with pytest.raises(RuntimeError, match="aggregation failed"):
        await service.approve_submission(conn, SimpleNamespace(uuid="teacher", role="teacher", teachers_id=7), 8,
                                         SubmissionApproval(score=25, version=1), None)
    sql, params = next(call.args for call in cur.execute.await_args_list
                       if "FROM submissions s JOIN students" in call.args[0])
    assert "JOIN users u ON u.uuid=st.uuid" in sql and "u.is_deleted=FALSE" in sql
    assert "st.retention_until >= %s" in sql and "FOR UPDATE" in sql
    assert sql.count("%s") == len(params)
    assert any("UPDATE submissions SET" in call.args[0] for call in cur.execute.await_args_list)
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


@pytest.mark.security
async def test_changed_homeroom_assignment_denies_approval(monkeypatch):
    conn, cur = MagicMock(), AsyncMock()
    conn.cursor.return_value.__aenter__.return_value = cur
    conn.autocommit, conn.rollback, conn.commit = AsyncMock(), AsyncMock(), AsyncMock()
    cur.fetchone.side_effect = [
        {"year_id": 1}, {"year": 2026, "status": "ACTIVE"},
        {"position": "정담임", "grade": 2, "class_no": 2},
        {"scope_grade": 2, "scope_class": 1},
    ]
    auth = AsyncMock()
    monkeypatch.setattr(service, "authorize_submission_access", auth)
    actor = SimpleNamespace(uuid="teacher", role="teacher", teachers_id=7, year_id=1,
                            position="정담임", grade=2, class_no=1)
    from core.exceptions import AppException, ErrorCode
    with pytest.raises(AppException) as error:
        await service.approve_submission(conn, actor, 8, SubmissionApproval(score=25, version=1), None)
    assert error.value.error_code == ErrorCode.FORBIDDEN_CLASS_ACCESS
    assert auth.await_args.args[0].class_no == 2 and actor.class_no == 1
    assert not any("UPDATE submissions" in c.args[0] for c in cur.execute.await_args_list)
    conn.rollback.assert_awaited_once()
