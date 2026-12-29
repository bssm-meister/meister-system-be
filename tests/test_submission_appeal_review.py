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
        {"position": "정담임", "grade": 2, "class_no": 1},
        {"status_code": 6, "version": 2, "activity_grade": 2, "activity_date": None, "max_score": 50,
         "approval_stage": "TEACHER_CONFIRMED" if expected == 3 else "REJECTED", "granted_score": 40,
         "scope_grade": 2, "scope_class": 1},
        history,
    ]
    monkeypatch.setattr(service, "authorize_submission_access", AsyncMock())
    monkeypatch.setattr(service, "record_audit_log", AsyncMock())
    monkeypatch.setattr(service, "get_client_ip", lambda request: None)
    body = AppealReview(decision="REJECT", comment="기각", version=2)
    actor = SimpleNamespace(uuid="test", role="teacher", teachers_id=1)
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
    sql, params = next(call.args for call in cur.execute.await_args_list
                       if "FROM submissions s JOIN students" in call.args[0])
    assert "JOIN users u ON u.uuid=st.uuid" in sql and "u.is_deleted=FALSE" in sql
    assert "st.retention_until >= %s" in sql and "FOR UPDATE" in sql
    assert sql.count("%s") == len(params)


@pytest.mark.security
async def test_changed_homeroom_assignment_denies_appeal_review(monkeypatch):
    conn, cur = MagicMock(), AsyncMock()
    conn.cursor.return_value.__aenter__.return_value = cur
    conn.autocommit, conn.rollback, conn.commit = AsyncMock(), AsyncMock(), AsyncMock()
    cur.fetchone.side_effect = [
        {"year_id": 1}, {"status": "ACTIVE"},
        {"position": "정담임", "grade": 2, "class_no": 2},
        {"scope_grade": 2, "scope_class": 1},
    ]
    auth = AsyncMock()
    monkeypatch.setattr(service, "authorize_submission_access", auth)
    actor = SimpleNamespace(uuid="teacher", role="teacher", teachers_id=7, year_id=1,
                            position="정담임", grade=2, class_no=1)
    with pytest.raises(AppException) as error:
        await service.review_appeal(conn, actor, 1, AppealReview(decision="REJECT", comment="검토", version=2), None)
    assert error.value.error_code == ErrorCode.FORBIDDEN_CLASS_ACCESS
    assert auth.await_args.args[0].class_no == 2 and actor.class_no == 1
    assert not any("UPDATE submissions" in c.args[0] for c in cur.execute.await_args_list)
    conn.rollback.assert_awaited_once()


@pytest.mark.security
async def test_admin_review_does_not_require_teacher_assignment(monkeypatch):
    conn, cur = MagicMock(), AsyncMock()
    conn.cursor.return_value.__aenter__.return_value = cur
    conn.autocommit, conn.rollback, conn.commit = AsyncMock(), AsyncMock(), AsyncMock()
    cur.rowcount = 1
    cur.fetchone.side_effect = [
        {"year_id": 1}, {"status": "ACTIVE"},
        {"status_code": 6, "version": 2, "activity_grade": 2, "activity_date": None,
         "max_score": 50, "approval_stage": "TEACHER_CONFIRMED", "granted_score": 40},
        {"old_status_code": 3, "old_score": 40},
    ]
    monkeypatch.setattr(service, "authorize_submission_access", AsyncMock())
    monkeypatch.setattr(service, "record_audit_log", AsyncMock())
    monkeypatch.setattr(service, "get_client_ip", lambda request: None)
    actor = SimpleNamespace(uuid="admin", role="admin", teachers_id=None)
    result = await service.review_appeal(conn, actor, 1, AppealReview(decision="REJECT", comment="검토", version=2), None)
    assert result.status_code == 3
    assert not any("teacher_yearly_assignments" in c.args[0] for c in cur.execute.await_args_list)
    conn.commit.assert_awaited_once()
