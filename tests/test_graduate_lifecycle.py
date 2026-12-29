from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.authorization import ensure_not_graduated
from core.exceptions import AppException, ErrorCode
from schemas.years import NewYear
from services import years


def test_ensure_not_graduated_blocks_graduated_student():
    grad = SimpleNamespace(role="student", enrollment_status="GRADUATED")
    with pytest.raises(AppException) as exc:
        ensure_not_graduated(grad)
    assert exc.value.error_code == ErrorCode.FORBIDDEN

    enrolled = SimpleNamespace(role="student", enrollment_status="ENROLLED")
    assert ensure_not_graduated(enrolled) is enrolled

    legacy_stub = SimpleNamespace(role="student")
    assert ensure_not_graduated(legacy_stub) is legacy_stub

    staff = SimpleNamespace(role="teacher", enrollment_status="GRADUATED")
    assert ensure_not_graduated(staff) is staff


async def test_create_year_purges_two_year_old_graduates(monkeypatch):
    cur = MagicMock(lastrowid=9)
    cur.execute = AsyncMock()
    cur.fetchall = AsyncMock(return_value=[{"student_id": 42, "uuid": "grad-uuid-1"}])

    captured_details = {}

    @asynccontextmanager
    async def fake_tx(conn, actor, action, year, ip_address, details, **kwargs):
        yield cur
        captured_details.update(details)

    purge_mock = AsyncMock(side_effect=lambda _c, _sid, _uid, files: files.append("submissions/doc.pdf"))
    revoke_mock = AsyncMock()
    unlink_mock = AsyncMock()

    monkeypatch.setattr(years, "transaction", fake_tx)
    monkeypatch.setattr(years, "purge_expired_student_in_tx", purge_mock)
    monkeypatch.setattr(years, "revoke_all_user_tokens", revoke_mock)
    monkeypatch.setattr(years, "delete_upload_files_safely", unlink_mock)

    redis = MagicMock()
    await years.create_year(
        None,
        SimpleNamespace(uuid="admin"),
        NewYear(year=2028, status="GRACE_PERIOD"),
        "127.0.0.1",
        redis=redis,
    )

    last_sql, last_params = cur.execute.await_args_list[-1].args
    assert "enrollment_status = 'GRADUATED'" in last_sql
    assert last_params == (2026,)
    purge_mock.assert_awaited_once()
    assert captured_details["purged_graduates"] == 1
    revoke_mock.assert_awaited_once_with(redis, "grad-uuid-1")
    unlink_mock.assert_awaited_once_with(["submissions/doc.pdf"])
