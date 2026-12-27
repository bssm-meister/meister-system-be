from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.exceptions import AppException, ErrorCode
from routers import teacher_direct_grant as route
from schemas.teacher_direct_grant import DirectGrant, DirectGrantView
from services.teacher_direct_grant import grant_direct


@pytest.mark.parametrize(("owner", "consumed", "code"), [
    (99, False, ErrorCode.FORBIDDEN), (5, True, ErrorCode.TEMPORARY_ITEM_CONSUMED),
])
async def test_temporary_item_must_belong_to_grantor_and_be_unused(owner, consumed, code):
    conn, cur = MagicMock(), AsyncMock()
    conn.cursor.return_value.__aenter__.return_value = cur
    conn.autocommit = AsyncMock()
    conn.rollback = AsyncMock()
    conn.commit = AsyncMock()
    cur.fetchone.side_effect = [
        {"year_id": 1},
        {"is_active": True, "is_temporary": True, "is_consumed": consumed, "created_by_teacher_id": owner},
    ]
    with pytest.raises(AppException) as error:
        await grant_direct(conn, SimpleNamespace(role="teacher", teachers_id=5),
                           DirectGrant(student_id=2, item_id=3, score=10), None)
    assert error.value.error_code == code
    assert not any("INSERT" in call.args[0] for call in cur.execute.await_args_list)
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


async def test_direct_grant_accepts_activity_date_alias_and_forwards_to_service(monkeypatch):
    body = DirectGrant(student_id=2, item_id=3, score=10, activityDate="2026-04-15")
    assert body.activity_date == date(2026, 4, 15)

    grant = AsyncMock(return_value=DirectGrantView(submission_id=99, student_id=2, score=10.0))
    monkeypatch.setattr(route, "check_rate_limit", AsyncMock())
    monkeypatch.setattr(route, "authorize_student_access", AsyncMock())
    monkeypatch.setattr(route, "grant_direct", grant)
    monkeypatch.setattr(route, "get_client_ip", lambda request: "127.0.0.1")

    res = await route.teacher_direct_grant(
        body, None, actor=SimpleNamespace(uuid="teacher", role="teacher"), conn=object(), redis=object()
    )
    assert res.data.submission_id == 99
    assert grant.await_args.kwargs["activity_date"] == date(2026, 4, 15)
