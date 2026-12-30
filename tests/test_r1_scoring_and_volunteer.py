"""R1 회귀 테스트: 배점유형 단순화, 고정/등급표 입력 검증, 2026 운영계획 기준 산정, 학생 봉사 제출 차단 및 모의 계산."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from test_volunteer_plans import headers as plan_headers
from test_volunteer_records import RecordConn, RecordCursor, seed_record

from core.authorization import Actor, get_current_user
from core.database import get_db, get_redis
from core.exceptions import AppException, ErrorCode
from core.security import create_access_token
from main import app
from routers import student_submission_create as sub_create_route
from schemas.submission_approval import SubmissionApproval
from schemas.teacher_direct_grant import DirectGrant
from services import criteria_item_creation as item_create_svc
from services import criteria_item_update as item_update_svc
from services import submission_approval as sub_approve_svc
from services import submission_details as sub_detail_svc
from services import teacher_direct_grant as direct_grant_svc
from services.calculator import (
    calculate_attendance_score,
    calculate_cumulative_certification,
    calculate_green_mileage_score,
    calculate_recommended_score,
    calculate_student_certification,
    calculate_volunteer_certification_score,
)
from services.student_annual_status import annual_status


def _criteria_conn(*, area_name: str = "전문기술역량", previous_item: dict | None = None):
    conn, cur = MagicMock(), MagicMock(lastrowid=99)
    conn.autocommit = AsyncMock()
    conn.commit = AsyncMock()
    conn.rollback = AsyncMock()
    cur.execute = AsyncMock()
    if previous_item is None:
        cur.fetchone = AsyncMock(
            side_effect=[
                {"year_id": 1},
                {"status": "ACTIVE"},
                {"area_id": 2, "name": area_name, "grade": 0, "max_score": Decimal(80)},
            ]
        )
    else:
        cur.fetchone = AsyncMock(
            side_effect=[
                {"year_id": 1, "area_id": 2},
                {"status": "ACTIVE"},
                {"max_score": Decimal(80), "area_name": area_name},
                previous_item,
                None,  # no existing approved submissions blocking update
            ]
        )
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)
    return conn, cur


# ---------------------------------------------------------------------------
# R1-1: 배점유형 단순화 (FIXED=1, LOOKUP_TABLE=3, 봉사 전용 HOURLY_ACCUMULATED=4)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "scoring_type,rule_config",
    [
        (1, {"type": "FIXED", "score": 10}),
        (3, {"type": "LOOKUP_TABLE", "table": [{"label": "최우수상(1위)", "score": 20}]}),
    ],
)
async def test_r1_1_create_and_patch_item_allow_fixed_and_lookup_via_http(
    monkeypatch, redis_wrapper, scoring_type, rule_config
):
    admin = Actor(uuid="admin-u", id="admin01", name="관리자", role="admin", role_code=2)
    monkeypatch.setattr(item_create_svc, "record_audit_log", AsyncMock())
    monkeypatch.setattr(item_update_svc, "record_audit_log", AsyncMock())
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: admin)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)
    try:
        conn_create, _ = _criteria_conn()
        app.dependency_overrides[get_db] = lambda: conn_create
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            res = await client.post(
                "/api/v2/criteria/areas/2/items",
                json={
                    "name": "외부 경진대회",
                    "target_grade": 0,
                    "max_score": 30,
                    "scoring_type": scoring_type,
                    "rule_config": rule_config,
                },
            )
        assert res.status_code == 201, res.text

        prev = {
            "item_id": 10,
            "area_id": 2,
            "name": "기존 항목",
            "max_score": Decimal(30),
            "scoring_type": 1 if scoring_type == 3 else 3,
            "rule_config": None,
            "is_active": True,
            "is_temporary": False,
        }
        conn_patch, _ = _criteria_conn(previous_item=prev)
        app.dependency_overrides[get_db] = lambda: conn_patch
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            res_patch = await client.patch(
                "/api/v2/criteria/items/10",
                json={"scoring_type": scoring_type, "rule_config": rule_config},
            )
        assert res_patch.status_code == 200, res_patch.text
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize("bad_type", [2, 4, 5, 6, 7, 8])
async def test_r1_1_create_and_patch_block_disallowed_types_on_non_volunteer(
    monkeypatch, redis_wrapper, bad_type
):
    admin = Actor(uuid="admin-u", id="admin01", name="관리자", role="admin", role_code=2)
    monkeypatch.setattr(item_create_svc, "record_audit_log", AsyncMock())
    monkeypatch.setattr(item_update_svc, "record_audit_log", AsyncMock())
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: admin)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)
    try:
        conn_create, cur_create = _criteria_conn(area_name="전문기술역량")
        app.dependency_overrides[get_db] = lambda: conn_create
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            r_create = await client.post(
                "/api/v2/criteria/areas/2/items",
                json={
                    "name": "자격증 취득",
                    "target_grade": 0,
                    "max_score": 30,
                    "scoring_type": bad_type,
                },
            )
        assert r_create.status_code == 400
        assert r_create.json()["code"] == "VALIDATION_ERROR"
        assert not any("INSERT INTO evaluation_items" in c.args[0] for c in cur_create.execute.await_args_list)

        prev = {
            "item_id": 10,
            "area_id": 2,
            "name": "자격증 취득",
            "max_score": Decimal(30),
            "scoring_type": 1,
            "rule_config": None,
            "is_active": True,
            "is_temporary": False,
        }
        conn_patch, _ = _criteria_conn(area_name="전문기술역량", previous_item=prev)
        app.dependency_overrides[get_db] = lambda: conn_patch
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            r_patch = await client.patch(
                "/api/v2/criteria/items/10",
                json={"scoring_type": bad_type},
            )
        assert r_patch.status_code == 400
        assert r_patch.json()["code"] == "VALIDATION_ERROR"
    finally:
        app.dependency_overrides.clear()


async def test_r1_1_hourly_allowed_for_volunteer_items_on_create_and_patch(monkeypatch, redis_wrapper):
    admin = Actor(uuid="admin-u", id="admin01", name="관리자", role="admin", role_code=2)
    monkeypatch.setattr(item_create_svc, "record_audit_log", AsyncMock())
    monkeypatch.setattr(item_update_svc, "record_audit_log", AsyncMock())
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: admin)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)
    try:
        conn_create, _ = _criteria_conn(area_name="인성/직업의식")
        app.dependency_overrides[get_db] = lambda: conn_create
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            r_create = await client.post(
                "/api/v2/criteria/areas/2/items",
                json={
                    "name": "교내외 봉사활동",
                    "target_grade": 0,
                    "max_score": 24,
                    "scoring_type": 4,
                    "rule_config": {"type": "HOURLY_ACCUMULATED", "unit_score": 0.3, "max_score": 24},
                },
            )
        assert r_create.status_code == 201, r_create.text

        prev = {
            "item_id": 12,
            "area_id": 2,
            "name": "교내외 봉사시간",
            "max_score": Decimal(24),
            "scoring_type": 1,
            "rule_config": None,
            "is_active": True,
            "is_temporary": False,
        }
        conn_patch, _ = _criteria_conn(area_name="인성/직업의식", previous_item=prev)
        app.dependency_overrides[get_db] = lambda: conn_patch
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            r_patch = await client.patch(
                "/api/v2/criteria/items/12",
                json={"scoring_type": 4, "rule_config": {"type": "HOURLY_ACCUMULATED", "unit_score": 0.3}},
            )
        assert r_patch.status_code == 200, r_patch.text
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize(
    "payload",
    [
        {"name": "일반코딩대회"},
        {"name": "일반코딩대회", "scoring_type": 4},
    ],
)
async def test_r1_1_patch_blocks_renaming_volunteer_item_to_non_volunteer_while_keeping_hourly(
    monkeypatch, redis_wrapper, payload
):
    admin = Actor(uuid="admin-u", id="admin01", name="관리자", role="admin", role_code=2)
    monkeypatch.setattr(item_update_svc, "record_audit_log", AsyncMock())
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: admin)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)
    try:
        prev = {
            "item_id": 12,
            "area_id": 2,
            "name": "교내외 봉사시간",
            "max_score": Decimal(24),
            "scoring_type": 4,
            "rule_config": {"type": "HOURLY_ACCUMULATED", "unit_score": 0.3},
            "is_active": True,
            "is_temporary": False,
        }
        conn_patch, _ = _criteria_conn(area_name="인성/직업의식", previous_item=prev)
        app.dependency_overrides[get_db] = lambda: conn_patch
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            r_patch = await client.patch("/api/v2/criteria/items/12", json=payload)
        assert r_patch.status_code == 400, r_patch.text
        assert r_patch.json()["code"] == "VALIDATION_ERROR"
    finally:
        app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# R1-2: 고정점수형 강제, 등급표 텍스트 매칭, 상세 rule_config, achieved_value 저장
# ---------------------------------------------------------------------------


async def test_r1_2_direct_grant_and_approval_enforce_fixed_score(monkeypatch):
    monkeypatch.setattr(direct_grant_svc, "record_audit_log", AsyncMock())
    teacher = Actor(uuid="t-1", id="t1", name="교사", role="teacher", role_code=1, teachers_id=11)

    def _grant_conn():
        conn, cur = MagicMock(), MagicMock(lastrowid=31)
        conn.autocommit = AsyncMock()
        conn.commit = AsyncMock()
        conn.rollback = AsyncMock()
        cur.execute = AsyncMock()
        cur.rowcount = 1
        cur.fetchone = AsyncMock(
            side_effect=[
                {"year_id": 1, "year": 2026},
                {
                    "is_active": True,
                    "is_temporary": False,
                    "is_consumed": False,
                    "created_by_teacher_id": None,
                    "scoring_type": 1,
                    "rule_config": '{"type": "FIXED", "score": 10}',
                    "target_grade": 0,
                    "area_grade": 0,
                    "max_score": Decimal(20),
                },
                {"grade": 2},
            ]
        )
        conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
        conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)
        return conn

    # 불일치 점수 -> INVALID_SCORE
    bad_conn = _grant_conn()
    with pytest.raises(AppException) as err_bad:
        await direct_grant_svc.grant_direct(
            bad_conn,
            teacher,
            DirectGrant(student_id=101, item_id=5, score=Decimal(15), content="수상"),
            "127.0.0.1",
        )
    assert err_bad.value.error_code == ErrorCode.INVALID_SCORE
    bad_conn.rollback.assert_awaited_once()

    # 고정 점수와 일치 -> 성공
    ok_conn = _grant_conn()
    granted = await direct_grant_svc.grant_direct(
        ok_conn,
        teacher,
        DirectGrant(student_id=101, item_id=5, score=Decimal(10), content="수상"),
        "127.0.0.1",
    )
    assert granted.score == 10.0
    ok_conn.commit.assert_awaited_once()

    # submission_approval 고정점수 강제
    def _approve_conn():
        conn, cur = MagicMock(), MagicMock()
        conn.autocommit = AsyncMock()
        conn.commit = AsyncMock()
        conn.rollback = AsyncMock()
        cur.execute = AsyncMock()
        cur.rowcount = 1
        cur.fetchone = AsyncMock(
            side_effect=[
                {"year_id": 1},
                {"year": 2026, "status": "ACTIVE"},
                {"position": "정담임", "grade": 1, "class_no": 1},
                {
                    "student_id": 101,
                    "status_code": 1,
                    "granted_score": Decimal(0),
                    "version": 1,
                    "activity_date": date(2026, 4, 1),
                    "data_source": "STUDENT_SUBMISSION",
                    "approval_stage": "SUBMITTED",
                    "activity_grade": 2,
                    "scope_grade": 1,
                    "scope_class": 1,
                    "area_id": 3,
                    "scoring_type": 1,
                    "rule_config": {"type": "FIXED", "score": 10},
                    "max_score": Decimal(20),
                },
            ]
        )
        conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
        conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)
        return conn

    monkeypatch.setattr(sub_approve_svc, "authorize_submission_access", AsyncMock())
    monkeypatch.setattr(sub_approve_svc, "record_audit_log", AsyncMock())
    monkeypatch.setattr(
        sub_approve_svc,
        "load_annual_status",
        AsyncMock(return_value={"total_score": 10.0, "areas": [{"area_id": 3, "score": 10.0}]}),
    )

    bad_app_conn = _approve_conn()
    with pytest.raises(AppException) as err_app:
        await sub_approve_svc.approve_submission(
            bad_app_conn, teacher, 8, SubmissionApproval(score=Decimal(8), version=1), None
        )
    assert err_app.value.error_code == ErrorCode.INVALID_SCORE
    bad_app_conn.rollback.assert_awaited_once()

    ok_app_conn = _approve_conn()
    approved = await sub_approve_svc.approve_submission(
        ok_app_conn, teacher, 8, SubmissionApproval(score=Decimal(10), version=1), None
    )
    assert approved.granted_score == 10.0
    ok_app_conn.commit.assert_awaited_once()


@pytest.mark.parametrize(
    "achieved_value,expected",
    [
        ("최우수상(1위)", 20.0),
        ("최우수상 (1위)", 20.0),
        ("S", 18.0),
        ("s", 18.0),
        ("심화(1~3급)", 15.0),
        ("IM 3 이상", 12.0),
        ("im3이상", 12.0),
    ],
)
def test_r1_2_lookup_table_supports_label_matching(achieved_value, expected):
    table_cfg = {
        "type": "LOOKUP_TABLE",
        "table": [
            {"label": "최우수상(1위)", "score": 20},
            {"label": "S", "score": 18},
            {"label": "심화(1~3급)", "score": 15},
            {"label": "IM 3 이상", "score": 12},
        ],
    }
    assert (
        calculate_recommended_score(
            3,
            30,
            rule_config=table_cfg,
            achieved_value=achieved_value,
        )
        == expected
    )
    rules = [{"condition_value": row["label"], "score": row["score"]} for row in table_cfg["table"]]
    assert (
        calculate_recommended_score(
            3,
            30,
            scoring_rules=rules,
            rule_config={"type": "LOOKUP_TABLE"},
            achieved_value=achieved_value,
        )
        == expected
    )


async def test_r1_2_submission_detail_includes_scoring_type_and_rule_config(monkeypatch):
    conn, cur = MagicMock(), MagicMock()
    conn.autocommit = AsyncMock()
    conn.commit = AsyncMock()
    conn.rollback = AsyncMock()
    cur.execute = AsyncMock()
    cur.fetchone = AsyncMock(
        return_value={
            "submission_id": 15,
            "student_id": 101,
            "item_id": 7,
            "item_name": "한국사능력검정",
            "scoring_type": 3,
            "rule_config": '{"type": "LOOKUP_TABLE", "table": [{"label": "심화(1~3급)", "score": 15}]}',
            "achieved_value": "심화(1~3급)",
            "detail": "심화 1급 합격",
            "description": None,
            "activity_date": date(2026, 4, 1),
            "file_path": None,
            "original_filename": None,
            "link_url": "https://example.com/cert",
            "status": "제출완료",
            "status_code": 1,
            "approval_stage": "SUBMITTED",
            "granted_score": Decimal(0),
            "teacher_comment": None,
            "version": 1,
        }
    )
    cur.fetchall = AsyncMock(return_value=[])
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)

    monkeypatch.setattr(sub_detail_svc, "record_audit_log", AsyncMock())
    monkeypatch.setattr(sub_detail_svc, "get_client_ip", lambda _r: "127.0.0.1")

    detail = await sub_detail_svc.load_submission_detail(conn, SimpleNamespace(uuid="t"), 15, None)
    assert detail.scoring_type == 3
    assert detail.rule_config == {"type": "LOOKUP_TABLE", "table": [{"label": "심화(1~3급)", "score": 15}]}
    assert detail.achieved_value == "심화(1~3급)"


async def test_r1_2_create_submission_stores_achieved_value(monkeypatch, redis_wrapper):
    student = Actor(uuid="stu-1", id="student21", name="홍길동", role="student", role_code=0, student_id=101)
    conn, cur = MagicMock(), MagicMock()
    conn.autocommit = AsyncMock()
    conn.commit = AsyncMock()
    conn.rollback = AsyncMock()
    cur.execute = AsyncMock()
    cur.lastrowid = 77
    cur.fetchone = AsyncMock(
        side_effect=[
            {"year_id": 1, "year": 2026},
            {"grade": 2},
            {
                "is_active": True,
                "is_temporary": False,
                "requires_evidence": False,
                "scoring_type": 3,
                "name": "한국사",
                "area_name": "인문학적 소양",
                "target_grade": 0,
                "area_grade": 0,
            },
        ]
    )
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)

    monkeypatch.setattr(sub_create_route, "record_audit_log", AsyncMock())
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: student)
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: conn)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)
    token = create_access_token("stu-1", login_id="student21", role="student")
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            res = await client.post(
                "/api/v2/submissions",
                headers={"Authorization": f"Bearer {token}"},
                data={
                    "item_id": "7",
                    "detail": "제70회 한국사능력검정시험",
                    "activity_date": "2026-04-01",
                    "achieved_value": "  심화(1~3급)  ",
                },
            )
        assert res.status_code == 201, res.text
        insert_call = next(
            c for c in cur.execute.await_args_list if "INSERT INTO submissions" in c.args[0]
        )
        assert "심화(1~3급)" in insert_call.args[1]
    finally:
        app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# R1-3: 2026 운영 안내·운영계획 기준 반영 (봉사·그린마일리지·출결 및 중복 방지)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "hours,expected",
    [
        (0, Decimal("0.00")),
        (10, Decimal("3.00")),
        (80, Decimal("24.00")),
        (100, Decimal("24.00")),
    ],
)
def test_r1_3_volunteer_certification_score(hours, expected):
    assert calculate_volunteer_certification_score(hours) == expected


@pytest.mark.parametrize(
    "merit,demerit,grade,expected",
    [
        (20, 0, 1, Decimal(10)),
        (15, 0, 2, Decimal(8)),
        (10, 0, 1, Decimal(6)),
        (5, 0, 2, Decimal(4)),
        (4, 0, 1, Decimal(2)),
        (5, 8, 1, Decimal(0)),  # 순벌점 -> 0점
        (6, 0, 3, Decimal(10)),
        (5, 0, 3, Decimal(8)),
        (4, 0, 3, Decimal(6)),
        (3, 0, 3, Decimal(4)),
        (2, 0, 3, Decimal(2)),
        (2, 5, 3, Decimal(0)),  # 3학년 순벌점 -> 0점
    ],
)
def test_r1_3_green_mileage_score_thresholds(merit, demerit, grade, expected):
    assert calculate_green_mileage_score(merit, demerit, grade=grade) == expected


def test_r1_3_attendance_score_deduction_and_floor():
    assert calculate_attendance_score() == Decimal("10.00")
    assert calculate_attendance_score(1, 2, 1, 2) == Decimal("8.00")
    assert calculate_attendance_score(15, 0, 0, 0) == Decimal("0.00")
    assert (
        calculate_attendance_score(
            attendance_records=[
                {"absence_unexcused": 1, "tardy_unexcused": 1, "early_leave_unexcused": 0, "result_unexcused": 0},
                {"absence_unexcused": 0, "tardy_unexcused": 1, "early_leave_unexcused": 2, "result_unexcused": 1},
            ]
        )
        == Decimal("8.00")
    )


def test_r1_3_certification_personality_rules_and_no_double_count():
    areas = [
        {"area_id": 1, "name": "직업기초능력", "ratio_pct": 10, "max_score": Decimal(40)},
        {"area_id": 2, "name": "전문기술역량", "ratio_pct": 30, "max_score": Decimal(120)},
        {"area_id": 3, "name": "인성/직업의식", "ratio_pct": 20, "max_score": Decimal(80)},
        {"area_id": 4, "name": "인문학적 소양", "ratio_pct": 20, "max_score": Decimal(80)},
        {"area_id": 5, "name": "외국어 능력", "ratio_pct": 20, "max_score": Decimal(80)},
    ]
    thresholds = {
        a["area_id"]: {"s_threshold_pct": Decimal(90), "a_threshold_pct": Decimal(80), "b_threshold_pct": Decimal(70)}
        for a in areas
    }
    # 1) 자동 반영: 봉사 40h(12점) + 그린마일리지 순상점 15(8점) + 출결 무결(10점) + 인성표창(10점) = 40점
    res = calculate_student_certification(
        areas,
        submissions=[
            {
                "area_id": 3,
                "item_id": 301,
                "item_name": "인성 표창",
                "status_code": 3,
                "granted_score": Decimal(10),
                "scoring_type": 1,
                "item_max_score": Decimal(10),
            }
        ],
        merits=[{"type": "+", "points": Decimal(15), "related_area": "인성/직업의식", "is_reflected": True}],
        thresholds_by_area=thresholds,
        student_grade=2,
        strict_thresholds=True,
        volunteer_hours=Decimal(40),
        attendance_records=[{"absence_unexcused": 0, "tardy_unexcused": 0, "early_leave_unexcused": 0, "result_unexcused": 0}],
        apply_operating_plan_personality_rules=True,
    )
    personality = next(a for a in res["areas"] if a["areaId"] == 3)
    assert personality["score"] == 40.0

    # 2) 이미 제출된 봉사/그린마일리지/출결 실적이 있으면 중복 합산되지 않음
    res_dup = calculate_student_certification(
        areas,
        submissions=[
            {"area_id": 3, "item_id": 302, "item_name": "교내외 봉사시간", "status_code": 3, "granted_score": Decimal(12), "scoring_type": 4, "item_max_score": Decimal(24)},
            {"area_id": 3, "item_id": 303, "item_name": "그린마일리지 상벌점", "status_code": 3, "granted_score": Decimal(8), "scoring_type": 3, "item_max_score": Decimal(10)},
            {"area_id": 3, "item_id": 304, "item_name": "출결사항", "status_code": 3, "granted_score": Decimal(10), "scoring_type": 1, "item_max_score": Decimal(10)},
        ],
        merits=[{"type": "+", "points": Decimal(15), "related_area": "인성/직업의식", "is_reflected": True}],
        thresholds_by_area=thresholds,
        student_grade=2,
        strict_thresholds=True,
        volunteer_hours=Decimal(40),
        attendance_records=[{"absence_unexcused": 0, "tardy_unexcused": 0, "early_leave_unexcused": 0, "result_unexcused": 0}],
        apply_operating_plan_personality_rules=True,
    )
    personality_dup = next(a for a in res_dup["areas"] if a["areaId"] == 3)
    assert personality_dup["score"] == 30.0

    # 3) annual_status 연동 확인
    annual = annual_status(
        {"year": 2026, "grade": 3, "class_no": 1, "number": 1},
        areas,
        [],
        [{"type": "+", "points": Decimal(6), "related_area": "인성/직업의식", "is_reflected": True}],
        None,
        {},
        Decimal(80),
        [{"area_id": a["area_id"], **thresholds[a["area_id"]]} for a in areas],
        attendance_records=[{"absence_unexcused": 1, "tardy_unexcused": 0, "early_leave_unexcused": 0, "result_unexcused": 0}],
    )
    # 3학년: 봉사 24 + 그린마일리지(6점->10점) + 출결(9점) = 43.0
    p_annual = next(a for a in annual["areas"] if a["area_id"] == 3)
    assert p_annual["score"] == 43.0

    # 4) cumulative 연동 확인 (봉사 90시간 -> 영역 점수 24점 상한, 졸업 요건 85시간 충족, 연도별 그린마일리지 합산)
    cum = calculate_cumulative_certification(
        areas,
        [],
        [
            {"year_id": 10, "grade": 1, "type": "+", "points": Decimal(20), "is_reflected": True},
            {"year_id": 11, "grade": 2, "type": "+", "points": Decimal(15), "is_reflected": True},
            {"year_id": 12, "grade": 3, "type": "+", "points": Decimal(6), "is_reflected": True},
        ],
        volunteer_records=[
            {"status": "APPROVED", "approved_hours": Decimal(90), "is_counted_as_volunteer": True, "is_disciplinary": False}
        ],
        thresholds_by_area=thresholds,
        strict_thresholds=True,
        student_grade=3,
        attendance_records=[{"absence_unexcused": 0, "tardy_unexcused": 0, "early_leave_unexcused": 0, "result_unexcused": 0}],
        apply_operating_plan_personality_rules=True,
    )
    p_cum = next(a for a in cum["areas"] if a["areaId"] == 3)
    # 봉사 24 + 그린마일리지 (10 + 8 + 10 = 28) + 출결 10 = 62.0
    assert p_cum["score"] == 62.0
    assert cum["cumulativeVolunteerHours"] == 90.0
    assert cum["volunteerRequirementMet"] is True


# ---------------------------------------------------------------------------
# R1-4: 학생 봉사 직접 제출 차단, 연계 내역·통계 조회, 모의 계산기
# ---------------------------------------------------------------------------


class VolunteerStatsCursor(RecordCursor):
    async def execute(self, sql, params=()):
        norm = " ".join(sql.upper().split())
        state = self.conn.state
        self._results, self.rowcount = [], 0
        if "FROM ACADEMIC_YEARS" in norm and "STATUS='ACTIVE'" in norm:
            y = next((y for y in state.academic_years if y["status"] == "ACTIVE"), None)
            self._results = [dict(y)] if y else []
        elif "FROM STUDENTS S JOIN USERS U ON U.UUID=S.UUID" in norm and "RETENTION_UNTIL" in norm:
            sid = int(params[0])
            self._results = [
                {"student_id": s["student_id"]}
                for s in state.students
                if s["student_id"] == sid and not s.get("is_deleted")
            ]
        elif "GROUP BY AY.YEAR,VR.SEMESTER,VR.SOURCE" in norm:
            sid = int(params[0])
            grouped: dict[tuple, Decimal] = {}
            for r in state.volunteer_records:
                if r["student_id"] != sid or r["status"] != "APPROVED" or r.get("is_deleted"):
                    continue
                ay = next(y for y in state.academic_years if y["year_id"] == r["year_id"])
                key = (
                    ay["year"],
                    r["semester"],
                    r["source"],
                    r["category"],
                    bool(r.get("is_disciplinary", False)),
                    bool(r.get("is_counted_as_volunteer", True)),
                )
                grouped[key] = grouped.get(key, Decimal(0)) + (r["approved_hours"] or Decimal(0))
            self._results = [
                {
                    "year": k[0],
                    "semester": k[1],
                    "source": k[2],
                    "category": k[3],
                    "is_disciplinary": k[4],
                    "is_counted_as_volunteer": k[5],
                    "hours": total,
                }
                for k, total in grouped.items()
            ]
        elif "SELECT COALESCE(SUM(VR.APPROVED_HOURS),0) AS HOURS" in norm:
            sid = int(params[0])
            total = sum(
                (r["approved_hours"] or Decimal(0))
                for r in state.volunteer_records
                if r["student_id"] == sid
                and r["status"] == "APPROVED"
                and not r.get("is_deleted")
                and not r.get("is_disciplinary")
                and r.get("is_counted_as_volunteer", True)
            )
            self._results = [{"hours": Decimal(total)}]
        else:
            return await super().execute(sql, params)
        self.conn.queries.append(norm)


class VolunteerStatsConn(RecordConn):
    def cursor(self, *args, **kwargs):
        return VolunteerStatsCursor(self)


@pytest.fixture
def volunteer_client(db_state, redis_wrapper, monkeypatch, tmp_path):
    from core.config import get_settings
    from services.volunteer_db import get_plan_database

    cfg = get_settings()
    monkeypatch.setattr(cfg, "UPLOAD_ROOT", str(tmp_path))
    monkeypatch.setattr(cfg, "UPLOAD_DIR", str(tmp_path))
    conn = VolunteerStatsConn(db_state)

    async def db():
        yield conn

    async def redis():
        yield redis_wrapper

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def database():
        yield conn

    app.dependency_overrides[get_db] = db
    app.dependency_overrides[get_redis] = redis
    app.dependency_overrides[get_plan_database] = lambda: database
    try:
        yield conn
    finally:
        app.dependency_overrides.clear()


async def test_r1_4_student_volunteer_submit_blocked_and_queries_work(volunteer_client, db_state):
    seed_record(
        db_state,
        student_id=101,
        source="EXCEL_1365",
        status="APPROVED",
        applied_hours=Decimal(70),
        approved_hours=Decimal(70),
    )
    stu_headers = plan_headers(db_state, "student21")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://testserver"
    ) as client:
        # 1) 학생 직접 봉사 기록/계획서 제출 차단 (403)
        r_rec = await client.post(
            "/api/v2/volunteer/records",
            headers=stu_headers,
            data={"title": "직접 신청"},
            files={"file": ("confirm.txt", b"safe", "text/plain")},
        )
        assert r_rec.status_code == 403

        r_plan = await client.post(
            "/api/v2/volunteer/plans",
            headers=stu_headers,
            data={"title": "사전 계획서"},
        )
        assert r_plan.status_code == 403

        # 2) 학생 조회 API는 정상 동작
        r_list = await client.get("/api/v2/volunteer/records", headers=stu_headers)
        assert r_list.status_code == 200
        assert r_list.json()["data"]["total"] == 1

        r_stats = await client.get("/api/v2/volunteer/stats/me", headers=stu_headers)
        assert r_stats.status_code == 200
        assert float(r_stats.json()["data"]["cumulative_hours"]) == 70.0

        # 3) 봉사 모의 계산: 70h + 15h -> 85h, 인정 80h, 21.0 -> 24.0 (+3.0), is_saved=False, DB 불변
        before_snapshot = list(db_state.volunteer_records)
        r_sim = await client.post(
            "/api/v2/volunteer/simulate",
            headers=stu_headers,
            json={"additional_hours": 15},
        )
        assert r_sim.status_code == 200, r_sim.text
        sim = r_sim.json()["data"]
        assert sim == {
            "current_hours": 70.0,
            "additional_hours": 15.0,
            "projected_hours": 85.0,
            "recognized_hours_cap": 80.0,
            "current_recognized_hours": 70.0,
            "projected_recognized_hours": 80.0,
            "current_score": 21.0,
            "projected_score": 24.0,
            "score_delta": 3.0,
            "max_cert_score": 24.0,
            "is_saved": False,
        }
        assert len(db_state.volunteer_records) == len(before_snapshot)

        # 비학생(교사) 차단 및 음수 입력 검증
        r_teacher = await client.post(
            "/api/v2/volunteer/simulate",
            headers=plan_headers(db_state, "homeroom21"),
            json={"additional_hours": 5},
        )
        assert r_teacher.status_code == 403

        r_neg = await client.post(
            "/api/v2/volunteer/simulate",
            headers=stu_headers,
            json={"additional_hours": -1},
        )
        assert r_neg.status_code == 400


async def test_r1_4_student_submission_create_blocks_volunteer_item(monkeypatch, db_state, redis_wrapper):
    stu_user = next(u for u in db_state.users if u["id"] == "student21")
    token = create_access_token(stu_user["uuid"], login_id="student21", role="student")

    conn, cur = MagicMock(), MagicMock()
    conn.autocommit = AsyncMock()
    conn.commit = AsyncMock()
    conn.rollback = AsyncMock()
    cur.execute = AsyncMock()
    cur.fetchone = AsyncMock(
        side_effect=[
            {"year_id": 1, "year": 2026},
            {"grade": 2},
            {
                "is_active": True,
                "is_temporary": False,
                "requires_evidence": False,
                "scoring_type": 4,
                "name": "교내외 봉사활동",
                "area_name": "인성/직업의식",
                "target_grade": 0,
                "area_grade": 0,
            },
        ]
    )
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)

    # auth lookup용으로 _load_actor_from_db를 사용하므로, DB 커서는 FakeCursor + 항목 조회만 override
    from tests.conftest import FakeConn, FakeCursor

    class SubCreateCursor(FakeCursor):
        async def execute(self, sql, params=()):
            norm = " ".join(sql.upper().split())
            if "YEAR_ID,YEAR FROM ACADEMIC_YEARS" in norm:
                self._results = [{"year_id": 1, "year": 2026}]
                return
            if "FROM EVALUATION_ITEMS I JOIN CERTIFICATION_AREAS A" in norm:
                self._results = [
                    {
                        "is_active": True,
                        "is_temporary": False,
                        "requires_evidence": False,
                        "scoring_type": 4,
                        "name": "교내외 봉사활동",
                        "area_name": "인성/직업의식",
                        "target_grade": 0,
                        "area_grade": 0,
                    }
                ]
                return
            if "FROM STUDENTS S JOIN USERS U ON U.UUID=S.UUID" in norm:
                self._results = [{"grade": 2}]
                return
            return await super().execute(sql, params)

    class SubCreateConn(FakeConn):
        def cursor(self, *args, **kwargs):
            return SubCreateCursor(self)

    sub_conn = SubCreateConn(db_state)
    monkeypatch.setattr(sub_create_route, "record_audit_log", AsyncMock())
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: sub_conn)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            res = await client.post(
                "/api/v2/submissions",
                headers={"Authorization": f"Bearer {token}"},
                data={"item_id": "4", "detail": "봉사활동 제출", "activity_date": "2026-04-01"},
            )
        assert res.status_code == 403
        assert res.json()["code"] == "FORBIDDEN"
    finally:
        app.dependency_overrides.clear()


async def test_patch_criteria_item_allows_moving_area_within_same_year(monkeypatch, redis_wrapper):
    admin = Actor(uuid="admin-u", id="admin01", name="관리자", role="admin", role_code=2)
    monkeypatch.setattr(item_update_svc, "record_audit_log", AsyncMock())
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: admin)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)
    try:
        prev = {
            "item_id": 10,
            "area_id": 3,
            "name": "전공 자격증",
            "max_score": Decimal(30),
            "scoring_type": 1,
            "rule_config": {"type": "FIXED", "score": 30},
            "is_active": True,
            "is_temporary": False,
        }
        conn, cur = MagicMock(), MagicMock(lastrowid=99)
        conn.autocommit = AsyncMock()
        conn.commit = AsyncMock()
        conn.rollback = AsyncMock()
        cur.execute = AsyncMock()
        cur.fetchone = AsyncMock(
            side_effect=[
                {"year_id": 1, "area_id": 3},
                {"status": "ACTIVE"},
                {"area_id": 3, "max_score": Decimal(80), "area_name": "인성/직업의식", "grade": 2},
                prev,
                {"area_id": 2, "max_score": Decimal(100), "area_name": "전문기술역량", "grade": 2},
                None,  # no approved submissions
            ]
        )
        conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
        conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)
        app.dependency_overrides[get_db] = lambda: conn

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            res = await client.patch("/api/v2/criteria/items/10", json={"area_id": 2})
        assert res.status_code == 200, res.text
        assert res.json()["data"]["area_id"] == 2
        update_calls = [c for c in cur.execute.await_args_list if "UPDATE evaluation_items" in c.args[0]]
        assert update_calls and update_calls[0].args[1][1] is True

        # 대상 영역이 없으면 404
        cur.fetchone = AsyncMock(
            side_effect=[
                {"year_id": 1, "area_id": 3},
                {"status": "ACTIVE"},
                {"area_id": 3, "max_score": Decimal(80), "area_name": "인성/직업의식", "grade": 2},
                prev,
                None,
            ]
        )
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            res_missing = await client.patch("/api/v2/criteria/items/10", json={"area_id": 999})
        assert res_missing.status_code == 404

        # 대상 영역 배점 상한 초과 시 400
        cur.fetchone = AsyncMock(
            side_effect=[
                {"year_id": 1, "area_id": 3},
                {"status": "ACTIVE"},
                {"area_id": 3, "max_score": Decimal(80), "area_name": "인성/직업의식", "grade": 2},
                prev,
                {"area_id": 4, "max_score": Decimal(20), "area_name": "외국어 능력", "grade": 2},
            ]
        )
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            res_cap = await client.patch("/api/v2/criteria/items/10", json={"area_id": 4})
        assert res_cap.status_code == 400
    finally:
        app.dependency_overrides.clear()
