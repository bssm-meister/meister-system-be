from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from core.exceptions import AppException, ErrorCode
from schemas.thresholds import ThresholdBatch
from services.calculator import calculate_area_grade, calculate_student_certification
from services.thresholds import save_thresholds


def _make_conn(fetchone_side_effect, fetchall_return_value):
    conn = MagicMock()
    conn.autocommit = AsyncMock()
    conn.commit = AsyncMock()
    conn.rollback = AsyncMock()
    cur = MagicMock()
    cur.execute = AsyncMock()
    cur.fetchone = AsyncMock(side_effect=fetchone_side_effect)
    cur.fetchall = AsyncMock(return_value=fetchall_return_value)
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)
    return conn, cur


def test_raw_score_schema_accepts_valid_explicit_and_inferred_modes():
    explicit = ThresholdBatch(
        year=2026,
        grade=0,
        mode="RAW_SCORE",
        thresholds=[
            {"area_id": 1, "grade": 0, "s_min_score": "240.00", "a_min_score": "210.00", "b_min_score": "180.00"}
        ],
    )
    assert explicit.row_modes() == {(1, 0): "RAW_SCORE"}
    assert explicit.grouped() == {
        (1, 0): {"S": Decimal("240.00"), "A": Decimal("210.00"), "B": Decimal("180.00")}
    }

    inferred = ThresholdBatch(
        year=2026,
        grade=0,
        thresholds=[{"area_id": 1, "grade": 0, "s_min_score": 240, "a_min_score": 210, "b_min_score": 180}],
    )
    assert inferred.row_modes() == {(1, 0): "RAW_SCORE"}
    assert inferred.grouped() == {(1, 0): {"S": Decimal(240), "A": Decimal(210), "B": Decimal(180)}}


@pytest.mark.parametrize(
    "payload",
    [
        # missing b_min_score
        {"year": 2026, "mode": "RAW_SCORE", "thresholds": [
            {"area_id": 1, "grade": 0, "s_min_score": 240, "a_min_score": 210}
        ]},
        # negative
        {"year": 2026, "mode": "RAW_SCORE", "thresholds": [
            {"area_id": 1, "grade": 0, "s_min_score": 240, "a_min_score": 210, "b_min_score": -1}
        ]},
        # inverted
        {"year": 2026, "mode": "RAW_SCORE", "thresholds": [
            {"area_id": 1, "grade": 0, "s_min_score": 200, "a_min_score": 210, "b_min_score": 180}
        ]},
        # equal
        {"year": 2026, "mode": "RAW_SCORE", "thresholds": [
            {"area_id": 1, "grade": 0, "s_min_score": 240, "a_min_score": 240, "b_min_score": 180}
        ]},
        # mixing pct and raw
        {"year": 2026, "mode": "RAW_SCORE", "thresholds": [
            {
                "area_id": 1, "grade": 0, "s_threshold_pct": 90,
                "s_min_score": 240, "a_min_score": 210, "b_min_score": 180,
            }
        ]},
        # explicit PERCENT mode with raw fields
        {"year": 2026, "mode": "PERCENT", "thresholds": [
            {"area_id": 1, "grade": 0, "s_min_score": 240, "a_min_score": 210, "b_min_score": 180}
        ]},
        # batch RAW_SCORE mode with row mode PERCENT
        {"year": 2026, "mode": "RAW_SCORE", "thresholds": [
            {
                "area_id": 1, "grade": 0, "mode": "PERCENT",
                "s_threshold_pct": 90, "a_threshold_pct": 80, "b_threshold_pct": 70,
            }
        ]},
        # batch RAW_SCORE mode with Level format
        {"year": 2026, "grade": 1, "mode": "RAW_SCORE", "thresholds": [
            {"area_id": 1, "grade_level": "S", "min_score": 90},
            {"area_id": 1, "grade_level": "A", "min_score": 80},
            {"area_id": 1, "grade_level": "B", "min_score": 70},
        ]},
        # PERCENT mode missing b_threshold_pct
        {"year": 2026, "thresholds": [
            {"area_id": 1, "grade": 0, "s_threshold_pct": 90, "a_threshold_pct": 80}
        ]},
        # exceeding Decimal(6,2) range
        {"year": 2026, "mode": "RAW_SCORE", "thresholds": [
            {"area_id": 1, "grade": 0, "s_min_score": "10000.00", "a_min_score": 210, "b_min_score": 180}
        ]},
    ],
)
def test_raw_score_schema_rejects_invalid_inputs(payload):
    with pytest.raises(ValidationError):
        ThresholdBatch(**payload)


async def test_save_thresholds_raw_score_computes_pct_and_stores_both(monkeypatch):
    conn, cur = _make_conn(
        fetchone_side_effect=[{"year_id": 10, "status": "ACTIVE"}, None],
        fetchall_return_value=[{"area_id": 1, "grade": 0, "max_score": Decimal("270.00")}],
    )
    audit = AsyncMock()
    monkeypatch.setattr("services.thresholds.record_audit_log", audit)
    body = ThresholdBatch(
        year=2026,
        grade=0,
        mode="RAW_SCORE",
        thresholds=[{"area_id": 1, "grade": 0, "s_min_score": 240, "a_min_score": 210, "b_min_score": 180}],
    )
    result = await save_thresholds(conn, SimpleNamespace(uuid="admin-u", role="admin"), body, "127.0.0.1")
    assert result["saved_count"] == 1
    upsert_call = cur.execute.await_args_list[-1]
    sql, params = upsert_call.args
    assert "s_min_score" in sql and "a_min_score" in sql and "b_min_score" in sql
    # ROUND_DOWN: 240/270*100 = 88.88, 210/270*100 = 77.77, 180/270*100 = 66.66
    assert params == (
        10, 0, 1,
        Decimal("88.88"), Decimal("77.77"), Decimal("66.66"),
        Decimal(240), Decimal(210), Decimal(180),
        Decimal("88.88"), Decimal("77.77"), Decimal("66.66"),
        Decimal(240), Decimal(210), Decimal(180),
    )
    assert audit.await_args.kwargs["details"]["areas"][0]["computed_pct"] == {
        "S": "88.88", "A": "77.77", "B": "66.66"
    }
    conn.commit.assert_awaited_once()


@pytest.mark.parametrize(
    ("max_score", "s_min"),
    [
        (Decimal("270.00"), Decimal("270.01")),
        (Decimal("0.00"), Decimal("10.00")),
    ],
)
async def test_save_thresholds_raw_score_rejects_over_max_or_zero_max(monkeypatch, max_score, s_min):
    conn, _ = _make_conn(
        fetchone_side_effect=[{"year_id": 10, "status": "ACTIVE"}, None],
        fetchall_return_value=[{"area_id": 1, "grade": 0, "max_score": max_score}],
    )
    monkeypatch.setattr("services.thresholds.record_audit_log", AsyncMock())
    body = ThresholdBatch(
        year=2026,
        grade=0,
        mode="RAW_SCORE",
        thresholds=[{"area_id": 1, "grade": 0, "s_min_score": s_min, "a_min_score": 5, "b_min_score": 1}],
    )
    with pytest.raises(AppException) as exc:
        await save_thresholds(conn, SimpleNamespace(uuid="admin-u", role="admin"), body, "127.0.0.1")
    assert exc.value.error_code == ErrorCode.VALIDATION_ERROR
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


async def test_save_thresholds_percent_mode_clears_stale_raw_scores(monkeypatch):
    previous = {
        "s_threshold_pct": Decimal("88.88"), "a_threshold_pct": Decimal("77.77"), "b_threshold_pct": Decimal("66.66"),
        "s_min_score": Decimal("240.00"), "a_min_score": Decimal("210.00"), "b_min_score": Decimal("180.00"),
    }
    conn, cur = _make_conn(
        fetchone_side_effect=[{"year_id": 10, "status": "ACTIVE"}, previous],
        fetchall_return_value=[{"area_id": 1, "grade": 0, "max_score": Decimal("270.00")}],
    )
    monkeypatch.setattr("services.thresholds.record_audit_log", AsyncMock())
    body = ThresholdBatch(
        year=2026,
        grade=0,
        mode="PERCENT",
        thresholds=[{"area_id": 1, "grade": 0, "s_threshold_pct": 90, "a_threshold_pct": 80, "b_threshold_pct": 70}],
    )
    await save_thresholds(conn, SimpleNamespace(uuid="admin-u", role="admin"), body, "127.0.0.1")
    sql, params = cur.execute.await_args_list[-1].args
    assert "s_min_score=NULL,a_min_score=NULL,b_min_score=NULL" in sql
    assert "NULL,NULL,NULL" in sql
    assert params == (
        10, 0, 1,
        Decimal(90), Decimal(80), Decimal(70),
        Decimal(90), Decimal(80), Decimal(70),
    )
    conn.commit.assert_awaited_once()


def test_calculator_raw_score_exactness_for_240_of_270():
    # Even if pct were rounded up to 88.89 (which percent-only mode would fail for 240/270=88.8888...),
    # raw-score mode evaluates directly against s_min_score=240.00 -> S.
    rule = {
        "s_threshold_pct": Decimal("88.89"),
        "a_threshold_pct": Decimal("77.78"),
        "b_threshold_pct": Decimal("66.67"),
        "s_min_score": Decimal("240.00"),
        "a_min_score": Decimal("210.00"),
        "b_min_score": Decimal("180.00"),
    }
    assert calculate_area_grade(Decimal("240.00"), Decimal("270.00"), rule, strict_thresholds=True) == "S"
    assert calculate_area_grade(Decimal("239.99"), Decimal("270.00"), rule, strict_thresholds=True) == "A"
    assert calculate_area_grade(Decimal("210.00"), Decimal("270.00"), rule, strict_thresholds=True) == "A"
    assert calculate_area_grade(Decimal("180.00"), Decimal("270.00"), rule, strict_thresholds=True) == "B"
    assert calculate_area_grade(Decimal("179.99"), Decimal("270.00"), rule, strict_thresholds=True) == "미달성"

    # Full certification regression with raw-score threshold rule
    areas = [{"area_id": 1, "name": "전문기술역량", "max_score": Decimal("270.00")}]
    subs = [{
        "area_id": 1, "item_id": 11, "status_code": 3, "granted_score": Decimal("240.00"),
        "scoring_type": 1, "item_max_score": Decimal("270.00"),
    }]
    result = calculate_student_certification(
        areas, subs, [], thresholds_by_area={1: rule}, strict_thresholds=True
    )
    assert result["areas"][0]["grade"] == "S"


@pytest.mark.parametrize(
    "bad_raw_rule",
    [
        {"s_min_score": 200, "a_min_score": 210, "b_min_score": 180},
        {"s_min_score": 240, "a_min_score": 240, "b_min_score": 180},
        {"s_min_score": 240, "a_min_score": 210, "b_min_score": -1},
        {"s_min_score": "NaN", "a_min_score": 210, "b_min_score": 180},
        {"s_min_score": "bad", "a_min_score": 210, "b_min_score": 180},
    ],
)
def test_calculator_raw_score_rejects_invalid_bounds(bad_raw_rule):
    with pytest.raises(AppException) as exc:
        calculate_area_grade(240, 270, bad_raw_rule, strict_thresholds=True)
    assert exc.value.error_code == ErrorCode.CONFLICT
