from io import BytesIO

import pytest
from openpyxl import Workbook

from core.exceptions import AppException
from services.submission_excel import parse_submission_excel


def workbook(*rows):
    book = Workbook()
    book.active.append(["student_id", "score"])
    for row in rows:
        book.active.append(row)
    data = BytesIO()
    book.save(data)
    data.seek(0)
    return data


def test_preserves_source_rows_and_accepts_zero_score():
    valid, errors = parse_submission_excel(workbook([11, 0], [12, -1], [13, 2.5]), 4)
    assert [(number, row.student_id) for number, row in valid] == [(2, 11), (4, 13)]
    assert valid[0][1].score == 0
    assert errors == [{"row": 3, "reason": "INVALID_ROW"}]


def test_rejects_formula_before_recording_any_rows():
    with pytest.raises(AppException):
        parse_submission_excel(workbook([11, 10], [12, "=1+1"]), 4)


def test_normalizes_ids_and_reports_duplicate_rows():
    valid, errors = parse_submission_excel(workbook(["101", 1], [101.0, 2], [102.5, 3]), 4)
    assert [(number, row.student_id) for number, row in valid] == [(2, 101)]
    assert errors == [
        {"row": 3, "student_id": 101, "reason": "DUPLICATE_STUDENT"},
        {"row": 4, "reason": "INVALID_ROW"},
    ]


@pytest.mark.asyncio
async def test_upload_reports_partial_failure_and_accepts_camel_item_id(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from starlette.datastructures import UploadFile

    from core.exceptions import ErrorCode
    from routers import submission_excel as route

    monkeypatch.setattr(route, "check_rate_limit", AsyncMock())
    monkeypatch.setattr(route, "academic_year", AsyncMock(return_value={"year_id": 1, "year": 2026}))
    grant = AsyncMock(side_effect=[None, AppException(ErrorCode.USER_NOT_FOUND)])
    monkeypatch.setattr(route, "grant_direct", grant)
    monkeypatch.setattr(route, "get_client_ip", lambda request: None)
    file = UploadFile(filename="scores.xlsx", file=workbook([11, 1], [12, 2]))
    result = await route.upload_submission_excel(
        None, file, None, 5, 2026, SimpleNamespace(uuid="admin"), object(), object(),
    )
    assert result.data.success_count == 1
    assert result.data.errors[0].row == 3
    assert result.data.errors[0].student_id == 12


@pytest.mark.asyncio
async def test_upload_rejects_conflicting_aliases(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from routers import submission_excel as route

    monkeypatch.setattr(route, "check_rate_limit", AsyncMock())
    with pytest.raises(AppException):
        await route.upload_submission_excel(None, None, 1, 2, None, SimpleNamespace(uuid="admin"), None, None)
