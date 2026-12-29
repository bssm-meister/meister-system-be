from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.exceptions import AppException, ErrorCode
from routers import student_cumulative_status as route


@pytest.mark.security
async def test_teacher_cannot_distinguish_other_class_from_missing_student(monkeypatch):
    monkeypatch.setattr(route, "check_rate_limit", AsyncMock())
    teacher = SimpleNamespace(uuid="teacher", role="teacher")
    monkeypatch.setattr(route, "cumulative_record", AsyncMock(return_value=[{"year_id": 1}]))
    monkeypatch.setattr(route, "authorize_student_access", AsyncMock(side_effect=AppException(ErrorCode.FORBIDDEN_CLASS_ACCESS)))
    with pytest.raises(AppException) as existing:
        await route.cumulative_status(None, 1, teacher, None, None)
    monkeypatch.setattr(route, "cumulative_record", AsyncMock(side_effect=AppException(ErrorCode.NOT_FOUND)))
    with pytest.raises(AppException) as missing:
        await route.cumulative_status(None, 2, teacher, None, None)
    assert existing.value.error_code == missing.value.error_code == ErrorCode.NOT_FOUND
    assert existing.value.status_code == missing.value.status_code == 404
