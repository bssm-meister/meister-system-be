"""통합 감사 Part C 재현: 풀 획득 전 JWT, 요청 내 Actor, 연도별 인가, 정리 실패."""

from datetime import timedelta
from decimal import Decimal

import pytest
from test_volunteer_awards import plan_conn as record_conn
from test_volunteer_plans import headers, seed_plan
from test_volunteer_records import client as record_client
from test_volunteer_records import seed_record

from core import authorization
from core.database import get_redis
from core.security import create_access_token
from main import app
from services.volunteer_db import get_plan_database

client = record_client
plan_conn = record_conn
pytestmark = pytest.mark.security


@pytest.mark.parametrize("token_kind", ["missing", "malformed", "expired", "bad-signature"])
async def test_jwt_rejected_before_any_database_redis_or_multipart(client, db_state, monkeypatch, token_kind):
    from starlette.requests import Request

    uid = next(u["uuid"] for u in db_state.users if u["id"] == "student21")
    valid = create_access_token(uid)
    bad_signature = valid.rsplit(".", 1)[0] + "." + ("A" * 43)
    value = {
        "missing": None,
        "malformed": "not.a.jwt",
        "expired": create_access_token(uid, expires_delta=timedelta(seconds=-60)),
        "bad-signature": bad_signature,
    }[token_kind]
    entered = []

    def forbidden_database():
        entered.append("database")
        raise AssertionError("JWT rejection must precede DB acquisition")

    async def forbidden_redis():
        entered.append("redis")
        raise AssertionError("JWT rejection must precede Redis acquisition")
        yield  # generator dependency interface

    def forbidden_form(*args, **kwargs):
        entered.append("multipart")
        raise AssertionError("Unauthenticated body must not be parsed")

    app.dependency_overrides[get_plan_database] = lambda: forbidden_database
    app.dependency_overrides[get_redis] = forbidden_redis
    monkeypatch.setattr(Request, "form", forbidden_form)
    h = {} if value is None else {"Authorization": "Bearer " + value}
    for path in ["/api/v2/volunteer/plans", "/api/v2/volunteer/records"]:
        r = await client.post(path, headers=h, files={"file": ("safe.txt", b"safe")})
        assert r.status_code == 401, r.text
    assert entered == []


async def test_request_actor_load_once_for_read_modify_and_separate_requests(client, db_state, monkeypatch):
    pid = seed_plan(db_state, student_id=101)
    rid = seed_record(db_state, student_id=101, source="EXCEL_1365", status="APPROVED", approved_hours=Decimal(1))
    original = authorization._load_actor_from_db
    loads = []

    async def counted(*args, **kwargs):
        actor = await original(*args, **kwargs)
        loads.append(actor.uuid)
        return actor

    monkeypatch.setattr(authorization, "_load_actor_from_db", counted)
    for path in [f"/api/v2/volunteer/plans/{pid}", f"/api/v2/volunteer/records/{rid}"]:
        before = len(loads)
        assert (await client.get(path, headers=headers(db_state))).status_code == 200
        assert len(loads) == before + 1
    before = len(loads)
    assert (
        await client.patch(
            f"/api/v2/volunteer/records/{rid}",
            headers=headers(db_state, "admin01"),
            json={"version": 1, "title": "Updated"},
        )
    ).status_code == 200
    assert len(loads) == before + 1
    assert (
        await client.get(f"/api/v2/volunteer/records/{rid}", headers=headers(db_state, "student22"))
    ).status_code == 404
    assert loads[-1] != loads[-2]  # 요청 사이 Actor를 캐시하지 않습니다.
    before = len(loads)
    r = await client.post(
        "/api/v2/volunteer/records/grant",
        headers=headers(db_state, "normal_t"),
        json={
            "student_id": 101,
            "title": "교내 봉사",
            "location_type": "INSCHOOL",
            "category": "GENERAL",
            "organization": "학교",
            "activity_date": "2026-12-14",
            "approved_hours": 1,
            "activity_content": "행사 지원",
        },
    )
    assert r.status_code == 201 and len(loads) == before + 1
