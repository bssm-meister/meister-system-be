from unittest.mock import AsyncMock

import pytest
from starlette.requests import Request

from core.exceptions import AppException, ErrorCode
from routers import teacher_student_detail as detail


def test_detail_combines_annual_scores_and_cumulative_volunteer_hours():
    annual = {
        "grade": 2, "class_no": 1, "number": 5, "total_score": 750.0,
        "net_demerits": 2.0,
        "areas": [{"area_id": 1, "name": "직업기초능력", "score": 90.0, "max_score": 100.0}],
    }
    cumulative = {"volunteer_requirement": {"completed_hours": 72.0, "is_satisfied": False}}

    result = detail.build_detail(101, "홍길동", annual, cumulative, 800.0)

    assert result.class_num == 1
    assert result.achievement_rate == 93.75
    assert result.area_scores[0].area_name == "직업기초능력"
    assert result.volunteer_hours.cumulative_hours == 72.0
    assert result.volunteer_hours.is_85h_fulfilled is False
    assert result.net_demerit_points == 2.0


@pytest.mark.asyncio
async def test_out_of_class_access_stops_before_loading_details(monkeypatch):
    monkeypatch.setattr(detail, "check_rate_limit", AsyncMock())
    monkeypatch.setattr(detail, "resolve_annual_year", AsyncMock(return_value=2026))
    deny = AsyncMock(side_effect=AppException(ErrorCode.FORBIDDEN_CLASS_ACCESS))
    monkeypatch.setattr(detail, "authorize_student_access", deny)
    load = AsyncMock()
    monkeypatch.setattr(detail, "cumulative_record", load)
    actor = detail.Actor(uuid="teacher", id="teacher", name="담임", role="teacher", role_code=1)
    request = Request({"type": "http"})
    conn = object()

    with pytest.raises(AppException):
        await detail.teacher_student_detail(request, 101, actor, conn, None)

    deny.assert_awaited_once_with(actor, 101, conn, year=2026, request=request)
    load.assert_not_awaited()
