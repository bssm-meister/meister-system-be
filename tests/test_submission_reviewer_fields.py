from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from services import submission_details as details_service
from services import submission_list as list_service


def _make_conn(fetchone_rows, fetchall_rows):
    conn, cur = MagicMock(), MagicMock()
    conn.autocommit = AsyncMock()
    conn.commit = AsyncMock()
    conn.rollback = AsyncMock()
    cur.execute = AsyncMock()
    cur.fetchone = AsyncMock(side_effect=fetchone_rows)
    cur.fetchall = AsyncMock(side_effect=fetchall_rows)
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)
    return conn, cur


async def test_student_submission_list_includes_detail_and_reviewer_name(monkeypatch):
    conn, cur = _make_conn(
        [{"total": 1}],
        [
            [
                {
                    "submission_id": 11,
                    "student_id": 1,
                    "student_name": "김학생",
                    "student_number": 2101,
                    "area_name": "전공기술",
                    "item_name": "교내 대회",
                    "detail": "교내 PostonAI 대회 우수",
                    "achieved_value": "우수상",
                    "activity_date": date(2026, 5, 10),
                    "status": "인정완료",
                    "status_code": 3,
                    "approval_stage": "TEACHER_CONFIRMED",
                    "granted_score": Decimal("3.00"),
                    "reviewer_name": "조유진",
                    "reviewed_at": datetime(2026, 5, 11, 1, 30, tzinfo=UTC),
                    "version": 1,
                    "created_at": datetime(2026, 5, 10, 2, 0, tzinfo=UTC),
                    "item_id": 4,
                    "area_id": 2,
                }
            ]
        ],
    )
    monkeypatch.setattr(list_service, "record_audit_log", AsyncMock())
    monkeypatch.setattr(list_service, "get_client_ip", lambda r: "127.0.0.1")

    actor = SimpleNamespace(uuid="t-1", role="teacher", teachers_id=7, student_id=None)
    rows, meta = await list_service.list_submissions(
        conn, actor, 1, 2026, None, None, 1, 20, None, student_view=True
    )

    assert meta.total_elements == 1
    row = rows[0].model_dump(mode="json")
    assert row["detail"] == "교내 PostonAI 대회 우수"
    assert row["achieved_value"] == "우수상"
    assert row["score"] == 3.0
    assert row["reviewer_name"] == "조유진"
    assert row["reviewed_at"] == "2026-05-11T10:30:00+09:00"
    sql = cur.execute.await_args_list[1].args[0]
    assert "LEFT JOIN teachers rt ON rt.teachers_id=s.reviewer_id" in sql
    assert "s.reviewed_at IS NOT NULL OR s.registered_by_uuid IS NOT NULL" in sql


async def test_submission_list_includes_reviewer_name(monkeypatch):
    conn, _ = _make_conn(
        [{"total": 1}],
        [
            [
                {
                    "submission_id": 12,
                    "student_id": 2,
                    "student_name": "박학생",
                    "student_number": 2102,
                    "area_name": "전공기술",
                    "item_name": "전공 자격증",
                    "detail": "정보처리기능사",
                    "achieved_value": "취득",
                    "activity_date": date(2026, 6, 1),
                    "status": "인정완료",
                    "status_code": 3,
                    "approval_stage": "TEACHER_CONFIRMED",
                    "granted_score": Decimal("5.00"),
                    "reviewer_name": "이담임",
                    "reviewed_at": None,
                    "version": 1,
                    "created_at": datetime(2026, 6, 1, 0, 0, tzinfo=UTC),
                    "item_id": 5,
                    "area_id": 2,
                }
            ]
        ],
    )
    monkeypatch.setattr(list_service, "record_audit_log", AsyncMock())
    monkeypatch.setattr(list_service, "get_client_ip", lambda r: "127.0.0.1")

    actor = SimpleNamespace(uuid="t-2", role="teacher", teachers_id=8, student_id=None)
    rows, _ = await list_service.list_submissions(
        conn, actor, None, 2026, None, 3, 1, 20, None, student_view=False
    )
    row = rows[0].model_dump(mode="json")
    assert row["reviewer_name"] == "이담임"
    assert row["achieved_value"] == "취득"
    assert row["reviewed_at"] is None


async def test_submission_detail_includes_reviewer_and_log_modifier_name(monkeypatch):
    conn, cur = _make_conn(
        [
            {
                "submission_id": 15,
                "student_id": 1,
                "item_id": 4,
                "item_name": "교내 대회",
                "scoring_type": 2,
                "rule_config": None,
                "achieved_value": "우수",
                "detail": "교내 PostonAI 대회 우수",
                "description": "상장 첨부",
                "activity_date": date(2026, 5, 10),
                "file_path": None,
                "original_filename": None,
                "link_url": None,
                "status": "인정완료",
                "status_code": 3,
                "approval_stage": "TEACHER_CONFIRMED",
                "granted_score": Decimal("3.00"),
                "teacher_comment": "확인",
                "reviewer_name": "조유진",
                "reviewed_at": datetime(2026, 5, 11, 0, 0, tzinfo=UTC),
                "version": 1,
            }
        ],
        [
            [
                {
                    "log_id": 100,
                    "action_type": "APPROVE",
                    "old_status_code": 1,
                    "new_status_code": 3,
                    "old_score": None,
                    "new_score": Decimal("3.00"),
                    "comment": "확인",
                    "modifier_name": "조유진",
                    "created_at": datetime(2026, 5, 11, 0, 0, tzinfo=UTC),
                }
            ]
        ],
    )
    monkeypatch.setattr(details_service, "record_audit_log", AsyncMock())
    monkeypatch.setattr(details_service, "get_client_ip", lambda r: "127.0.0.1")

    result = await details_service.load_submission_detail(conn, SimpleNamespace(), 15, None)
    data = result.model_dump(mode="json")
    assert data["reviewer_name"] == "조유진"
    assert data["reviewed_at"] == "2026-05-11T09:00:00+09:00"
    assert data["logs"][0]["modifier_name"] == "조유진"
    assert "modifier_uuid" not in data["logs"][0]
    detail_sql = cur.execute.await_args_list[0].args[0]
    assert "s.reviewed_at IS NOT NULL OR s.registered_by_uuid IS NOT NULL" in detail_sql
