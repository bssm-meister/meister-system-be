from unittest.mock import AsyncMock

import pytest

from core.exceptions import AppException, ErrorCode
from routers import submission_committee_deliberate as route
from tests.test_submission_committee_deliberate import database, deliberate


@pytest.mark.security
async def test_changed_version_during_deliberation_rolls_back(monkeypatch):
    conn, cur = database()
    cur.test_row["version"] = 2
    monkeypatch.setattr(route, "check_rate_limit", AsyncMock())
    monkeypatch.setattr(route, "record_audit_log", AsyncMock())
    with pytest.raises(AppException) as error:
        await deliberate(conn, "PASSED")
    assert error.value.error_code == ErrorCode.CONFLICT
    assert not any("UPDATE submissions" in c.args[0] for c in cur.execute.await_args_list)
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


@pytest.mark.security
async def test_submission_cannot_move_to_another_year_already_in_batch(monkeypatch):
    from starlette.requests import Request

    from core.authorization import Actor

    conn, cur = database()
    cur.test_row["year_id"] = 2
    cur.fetchone.side_effect = [
        {"year_id": 1, "version": 1}, {"year_id": 2, "version": 1},
        {"status": "ACTIVE"}, {"status": "ACTIVE"}, cur.test_row,
    ]
    monkeypatch.setattr(route, "check_rate_limit", AsyncMock())
    monkeypatch.setattr(route, "record_audit_log", AsyncMock())
    actor = Actor(uuid="admin", id="admin", name="관리자", role="admin", role_code=2)
    request = Request({"type": "http", "headers": [], "client": ("127.0.0.1", 1234)})
    with pytest.raises(AppException) as error:
        await route.committee_deliberate(route.CommitteeRequest(submission_ids=[5, 6], resolution="PASSED"),
                                        request, actor, conn, None)
    assert error.value.error_code == ErrorCode.CONFLICT
    assert not any("UPDATE submissions" in c.args[0] for c in cur.execute.await_args_list)
    conn.rollback.assert_awaited_once()
