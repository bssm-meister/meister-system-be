from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from routers import submission_batch_confirm as route


@pytest.mark.security
async def test_batch_confirm_locks_account_and_checks_retention(monkeypatch):
    conn, cur = MagicMock(), AsyncMock()
    conn.cursor.return_value.__aenter__.return_value = cur
    conn.autocommit, conn.rollback, conn.commit = AsyncMock(), AsyncMock(), AsyncMock()
    cur.rowcount = 1
    cur.fetchone.return_value = {
        "student_id": 1, "status_code": 1, "granted_score": None, "version": 1,
        "approval_stage": "SUBMITTED", "data_source": "STUDENT_SUBMISSION",
        "activity_date": None, "grade": 2, "year_id": 1, "year_status": "ACTIVE", "max_score": 50,
    }
    monkeypatch.setattr(route, "check_rate_limit", AsyncMock())
    monkeypatch.setattr(route, "record_audit_log", AsyncMock())
    monkeypatch.setattr(route, "get_client_ip", lambda request: None)
    body = route.BatchConfirm(entries=[route.ConfirmationEntry(submission_id=1, score=10, version=1)])
    await route.batch_confirm(body, None, SimpleNamespace(uuid="teacher", teachers_id=1), conn, None)
    sql, params = next(call.args for call in cur.execute.await_args_list if "FROM submissions s JOIN evaluation_items" in call.args[0])
    assert "u.is_deleted=FALSE" in sql and "st.retention_until >= %s" in sql
    assert "FOR UPDATE" in sql and sql.count("%s") == len(params)
    conn.commit.assert_awaited_once()
