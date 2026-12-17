"""통합 감사 Part C 재현: 풀 획득 전 JWT, 요청 내 Actor, 연도별 인가, 정리 실패."""

import pytest
from test_volunteer_records import client as record_client
from test_volunteer_records import plan_conn as record_conn

from core.exceptions import AppException, ErrorCode

client = record_client
plan_conn = record_conn
pytestmark = pytest.mark.security


@pytest.mark.parametrize(
    "verified,role,expected",
    [
        (False, "teacher", ErrorCode.VOLUNTEER_DAILY_LIMIT_EXCEEDED),
        (True, "teacher", None),
        (True, "student", ErrorCode.FORBIDDEN),
    ],
)
async def test_review_budget_distrusts_student_exception_flags(plan_conn, verified, role, expected):
    from datetime import date
    from decimal import Decimal

    from core.authorization import Actor
    from services.volunteer_record_validation import validate_reviewed_record_budget

    actor = Actor(uuid="internal", id="internal", name="Internal", role=role, role_code=1 if role == "teacher" else 0)
    row = {
        "volunteer_id": 0,
        "student_id": 101,
        "year_id": 1,
        "semester": 2,
        "activity_date": date(2026, 12, 14),
        "applied_hours": Decimal(8),
        "category": "GENERAL",
        "is_holiday": True,
        "has_no_classes": True,
        "special_reason": "student claim",
    }
    if expected is not None:
        with pytest.raises(AppException) as caught:
            await validate_reviewed_record_budget(
                plan_conn, actor, row, approved_hours=Decimal(8), verified_is_holiday=verified
            )
        assert caught.value.error_code == expected
    else:
        await validate_reviewed_record_budget(
            plan_conn, actor, row, approved_hours=Decimal(8), verified_is_holiday=verified
        )


async def test_integration_fixture_uses_utc(monkeypatch):
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("partc_utc_fixture", Path("tests/integration/conftest.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    queries = []

    class Cursor:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def execute(self, sql):
            queries.append(sql)

    class Connection:
        def cursor(self):
            return Cursor()

        async def rollback(self):
            pass

        def close(self):
            pass

    async def connect(**kwargs):
        return Connection()

    monkeypatch.setenv("RUN_INTEGRATION_TESTS", "1")
    monkeypatch.setattr(module.asyncmy, "connect", connect)
    stream = module.mysql_conn.__wrapped__()
    try:
        await anext(stream)
    finally:
        await stream.aclose()
    assert "SET time_zone = '+00:00'" in queries
    assert not any("+09:00" in sql for sql in queries)
