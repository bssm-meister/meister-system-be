from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from pydantic import ValidationError

from core.authorization import get_current_user
from core.database import get_db, get_redis
from core.exceptions import AppException
from main import app
from schemas.criteria_item_creation import CriteriaItemCreate
from services import criteria_item_creation as service
from services.calculator import SCORING_TYPE_NAMES, calculate_recommended_score


@pytest.mark.parametrize("code", list(SCORING_TYPE_NAMES))
def test_all_eight_types_follow_shared_calculator(code):
    body = CriteriaItemCreate(name="평가", target_grade=2, max_score=50, scoring_type=code,
                              rule_config={"type": SCORING_TYPE_NAMES[code]})
    score = calculate_recommended_score(scoring_type=code, rule_config=body.rule_config, item_max_score=body.max_score, numeric_value=10)
    assert 0 <= score <= 50


@pytest.mark.parametrize("config", [{"type": "UNKNOWN"}, {"type": "LOOKUP_TABLE"},
    {"rates": "fast"}, {"table": [1]}, {"score": "invalid"}, {"score": True}, {"rubric": "invalid"},
    {"brackets": [{"min": 10, "max": 1}]}, {"score": float("inf")},
    {"score": "1e999999999"}, {"score": "-1e999999999"}])
def test_malformed_config_is_rejected(config):
    with pytest.raises(ValidationError):
        CriteriaItemCreate(name="평가", target_grade=2, max_score=50, scoring_type=1, rule_config=config)


@pytest.mark.security
@pytest.mark.parametrize("extra", [{"is_temporary": True}, {"created_by_teacher_id": 2}, {"role": "teacher"}])
def test_server_fields_are_rejected(extra):
    with pytest.raises(ValidationError):
        CriteriaItemCreate(name="평가", target_grade=2, max_score=50, scoring_type=1, **extra)


def db(status="ACTIVE", cap=90):
    conn, cur = MagicMock(), MagicMock(lastrowid=8)
    conn.autocommit, conn.commit, conn.rollback = AsyncMock(), AsyncMock(), AsyncMock()
    cur.execute = AsyncMock()
    cur.fetchone = AsyncMock(side_effect=[{"year_id": 1}, {"status": status},
                                         {"area_id": 2, "grade": 0, "max_score": Decimal(cap)}])
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)
    return conn, cur


async def test_insert_keeps_metadata_and_audit_in_one_transaction(monkeypatch):
    conn, cur = db()
    audit = AsyncMock()
    monkeypatch.setattr(service, "record_audit_log", audit)
    body = CriteriaItemCreate(name="평가", target_grade=2, max_score=50, scoring_type=1,
                              rule_config={"type": "FIXED", "score": 50})
    result = await service.create_criteria_item(conn, SimpleNamespace(), 2, body, "127.0.0.1")
    assert result.item_id == 8
    assert cur.execute.await_args.args[1][:6] == (2, "평가", 2, Decimal(50), 1, True)
    assert audit.await_args.kwargs["target_id"] == 8
    assert audit.await_args.kwargs["ip_address"] == "127.0.0.1"
    conn.commit.assert_awaited_once()


@pytest.mark.security
@pytest.mark.parametrize("reason", ["closed", "cap", "audit"])
async def test_invalid_state_and_audit_failure_rollback(monkeypatch, reason):
    conn, _ = db("CLOSED" if reason == "closed" else "ACTIVE", 10 if reason == "cap" else 90)
    monkeypatch.setattr(service, "record_audit_log", AsyncMock(side_effect=RuntimeError("audit failed")))
    body = CriteriaItemCreate(name="평가", target_grade=2, max_score=50, scoring_type=1)
    with pytest.raises((AppException, RuntimeError)):
        await service.create_criteria_item(conn, SimpleNamespace(), 2, body, None)
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


@pytest.mark.security
@pytest.mark.parametrize("role", ["student", "teacher"])
async def test_only_admin_can_create(monkeypatch, redis_wrapper, role):
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: SimpleNamespace(role=role, uuid="u"))
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: MagicMock())
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        response = await c.post("/api/v2/criteria/areas/2/items", json={"name": "평가", "target_grade": 2,
                                                                      "max_score": 50, "scoring_type": 1})
    assert response.status_code == 403


@pytest.mark.parametrize("kind", ["BEST_WITH_BONUS", "SUM_CAP", "BEST_ONLY", "최대점제한형", "최상위인정형"])
def test_create_accepts_existing_composite_types(kind):
    body = CriteriaItemCreate(name="평가", target_grade=2, max_score=50, scoring_type=1,
                              rule_config={"type": kind, "max_score": 45})
    assert body.rule_config["type"] == kind


@pytest.mark.parametrize("bad_type", [2, 5, 6, 7, 8])
async def test_create_rejects_disallowed_scoring_types(monkeypatch, bad_type):
    conn, cur = db()
    monkeypatch.setattr(service, "record_audit_log", AsyncMock())
    body = CriteriaItemCreate(
        name="자격증",
        target_grade=2,
        max_score=30,
        scoring_type=bad_type,
        rule_config={"type": SCORING_TYPE_NAMES[bad_type]},
    )
    with pytest.raises(AppException) as exc:
        await service.create_criteria_item(conn, SimpleNamespace(), 2, body, "127.0.0.1")
    assert exc.value.error_code.value == "VALIDATION_ERROR"
    assert not any("INSERT INTO evaluation_items" in call.args[0] for call in cur.execute.await_args_list)
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


async def test_create_hourly_restricted_to_volunteer_items(monkeypatch):
    monkeypatch.setattr(service, "record_audit_log", AsyncMock())

    conn1, _ = db()
    non_vol = CriteriaItemCreate(
        name="교내 경진대회",
        target_grade=2,
        max_score=30,
        scoring_type=4,
        rule_config={"type": "HOURLY_ACCUMULATED", "unit_score": 1},
    )
    with pytest.raises(AppException) as exc:
        await service.create_criteria_item(conn1, SimpleNamespace(), 2, non_vol, "127.0.0.1")
    assert exc.value.error_code.value == "VALIDATION_ERROR"
    conn1.rollback.assert_awaited_once()

    conn2, _ = db()
    vol = CriteriaItemCreate(
        name="교내외 봉사시간",
        target_grade=0,
        max_score=24,
        scoring_type=4,
        rule_config={"type": "HOURLY_ACCUMULATED", "unit_score": 0.3, "max_score": 24},
    )
    created = await service.create_criteria_item(conn2, SimpleNamespace(), 2, vol, "127.0.0.1")
    assert created.item_id == 8
    conn2.commit.assert_awaited_once()


async def test_create_allows_fixed_and_lookup_table(monkeypatch):
    monkeypatch.setattr(service, "record_audit_log", AsyncMock())
    for sc_type, cfg in [
        (1, {"type": "FIXED", "score": 10}),
        (3, {"type": "LOOKUP_TABLE", "table": [{"label": "최우수상(1위)", "score": 20}]}),
    ]:
        conn, _ = db()
        body = CriteriaItemCreate(name="수상 실적", target_grade=0, max_score=20, scoring_type=sc_type, rule_config=cfg)
        created = await service.create_criteria_item(conn, SimpleNamespace(), 2, body, "127.0.0.1")
        assert created.item_id == 8
        conn.commit.assert_awaited_once()
