from io import BytesIO
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
from openpyxl import Workbook
from pydantic import ValidationError

from core.authorization import get_current_user
from core.database import get_db, get_redis
from core.exceptions import AppException
from main import app
from schemas.promotions import Prepare, Reassign, Review
from services.promotion_roster import classify, parse_roster
from services.promotions import reviewed_change


def workbook(*rows):
    book = Workbook()
    book.active.append(["학생고유번호", "학년", "반", "번호"])
    for row in rows:
        book.active.append(row)
    data = BytesIO()
    book.save(data)
    return data.getvalue()


def test_uid_matching_and_progression():
    roster = parse_roster(workbook(["001", 2, 1, 5], [2, 1, 1, 3]))
    assert set(roster) == {"001", "2"}
    assert classify(1, 2) == "PROMOTE"
    assert classify(1, 1) == "RETAIN"
    assert classify(3, None) == "GRADUATE"
    assert classify(None, 2) == "TRANSFER_IN"
    assert classify(1, None) == "TRANSFER_OUT"
    assert classify(1, 3) == "UNMATCHED"


@pytest.mark.security
@pytest.mark.parametrize(
    "row", [["001", 1, 1, 2], ["002", 2, 1, 5], ["=1+1", 2, 2, 1], ["002", 4, 1, 1], ["002", 1, 1, True]]
)
def test_invalid_roster(row):
    with pytest.raises(AppException):
        parse_roster(workbook(["001", 2, 1, 5], row))


@pytest.mark.security
def test_invalid_review_and_mapping():
    with pytest.raises(ValidationError):
        Prepare(source_year=2026, target_year=2028)
    with pytest.raises(ValidationError):
        Review(roster_token="t", enrollment_status="LEAVE", role="admin")
    with pytest.raises(ValidationError):
        Reassign(target_year=2027, mappings=[{"teacher_id": 1, "position": "정담임"}])
    with pytest.raises(ValidationError):
        Reassign(target_year=2027, mappings=[{"teacher_id": 1, "position": "일반교사"}] * 2)
    with pytest.raises(AppException):
        reviewed_change({"prev_grade": 1, "next_grade": None}, "GRADUATED")
    with pytest.raises(AppException):
        reviewed_change({"prev_grade": 1, "next_grade": None}, "ENROLLED")


@pytest.mark.security
@pytest.mark.parametrize("role", ["student", "teacher"])
async def test_admin_routes(monkeypatch, redis_wrapper, role):
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: MagicMock())
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: SimpleNamespace(role=role, uuid="other"))
    routes = {k: v for k, v in app.openapi()["paths"].items() if k.startswith("/api/v2/admin/promotions/")}
    assert len(routes) == 6
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for path, operations in routes.items():
            response = await client.request(next(iter(operations)), path.replace("{student_id}", "1"))
            assert response.status_code == 403
