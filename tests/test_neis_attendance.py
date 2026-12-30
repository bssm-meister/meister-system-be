import json
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from openpyxl import Workbook
from pydantic import ValidationError

from core.exceptions import AppException, ErrorCode
from schemas.neis_excel import AttendanceConfirm
from services import neis_attendance
from services.neis_excel_parser import parse_neis_attendance


def _build_attendance_xlsx(
    *,
    title: str = "공업계 공통과정(전문계) 1학년 3반",
    students: list[list] | None = None,
    formula: str | None = None,
    repeating_headers: bool = True,
) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(["학교생활기록부 출결상황"])
    ws.append([])
    ws.append([title])

    header1 = [
        "번 호", "성 명", "학 년", "수업일수",
        "결 석", None, None,
        "지 각", None, None,
        "조 퇴", None, None,
        "결 과", None, None,
        "특기사항",
    ]
    header2 = [
        None, None, None, None,
        "질병", "미인정", "기타",
        "질병", "미인정", "기타",
        "질병", "미인정", "기타",
        "질병", "미인정", "기타",
        None,
    ]
    rows = students if students is not None else [
        [1, "강승곤", 1, 93, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, "개근"],
        [2, "김철수", 1, 93, 1, 2, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, None],
    ]
    for idx, row in enumerate(rows):
        if idx == 0 or repeating_headers:
            ws.append(header1)
            ws.append(header2)
        ws.append(row)
    ws.append(["1 / 16 부산소프트웨어마이스터고등학교"])
    if formula is not None:
        ws["Q1"] = formula
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_parse_attendance_with_repeating_headers_and_footer():
    data = _build_attendance_xlsx()
    parsed = parse_neis_attendance(data)
    assert parsed["grade"] == 1
    assert parsed["class_no"] == 3
    assert len(parsed["students"]) == 2
    s1, s2 = parsed["students"]
    assert (s1["number"], s1["name"], s1["school_days"], s1["remarks"]) == (1, "강승곤", 93, "개근")
    assert (s2["number"], s2["absence_illness"], s2["absence_unexcused"], s2["tardy_unexcused"]) == (2, 1, 2, 1)


@pytest.mark.security
@pytest.mark.parametrize("formula", ["=SUM(1,2)", "=CMD|' /C calc'!A0", "+1+1", "@SUM(A1)"])
def test_parse_attendance_rejects_formulas(formula):
    with pytest.raises(AppException) as exc:
        parse_neis_attendance(_build_attendance_xlsx(formula=formula))
    assert exc.value.error_code == ErrorCode.INVALID_FILE_TYPE


def test_parse_attendance_rejects_negative_and_bad_magic():
    bad_rows = [[1, "강승곤", 1, 93, -1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, None]]
    with pytest.raises(AppException) as exc:
        parse_neis_attendance(_build_attendance_xlsx(students=bad_rows))
    assert exc.value.error_code == ErrorCode.VALIDATION_ERROR

    with pytest.raises(AppException) as exc2:
        parse_neis_attendance(b"not-a-zip")
    assert exc2.value.error_code == ErrorCode.INVALID_FILE_TYPE


def test_attendance_confirm_schema_validation():
    with pytest.raises(ValidationError):
        AttendanceConfirm(preview_token="a" * 32, score_mode="PERFECT_OR_DEDUCT")
    ok = AttendanceConfirm(
        preview_token="a" * 32,
        item_id=10,
        score_mode="PERFECT_OR_DEDUCT",
        perfect_score=Decimal("20.00"),
        unexcused_absence_penalty=Decimal(5),
        unexcused_late_penalty=Decimal(2),
    )
    assert ok.item_id == 10


async def test_preview_and_confirm_attendance_flow(monkeypatch):
    conn = MagicMock()
    conn.autocommit = AsyncMock()
    conn.commit = AsyncMock()
    conn.rollback = AsyncMock()
    cur = MagicMock()
    cur.execute = AsyncMock()
    cur.fetchall = AsyncMock(
        return_value=[
            {"student_id": 101, "student_uid": "20261301", "grade": 1, "class_no": 3, "number": 1, "name": "강승곤"},
            {"student_id": 102, "student_uid": "20261302", "grade": 1, "class_no": 3, "number": 2, "name": "다른이름"},
        ]
    )
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)

    store: dict[str, str] = {}
    redis = MagicMock()
    redis.setex = AsyncMock(side_effect=lambda k, ttl, v: store.__setitem__(k, v))

    monkeypatch.setattr(neis_attendance, "academic_year", AsyncMock(return_value={"year_id": 1, "year": 2026}))
    actor = SimpleNamespace(uuid="admin-u", role="admin", teachers_id=None, delegated_permissions=[])

    preview = await neis_attendance.preview_attendance(
        conn, actor, redis, _build_attendance_xlsx(), semester=1, year=2026
    )
    assert preview.matched_count == 1
    assert preview.unmatched_count == 1
    assert preview.unmatched[0].reason == "NAME_MISMATCH"
    assert f"neis_att_preview:{preview.preview_token}" in store

    # Confirm consumes token and upserts + grants
    monkeypatch.setattr(
        neis_attendance, "consume_one_time_key", AsyncMock(return_value=store.pop(f"neis_att_preview:{preview.preview_token}"))
    )
    monkeypatch.setattr(neis_attendance, "record_audit_log", AsyncMock())
    grant = AsyncMock()
    monkeypatch.setattr(neis_attendance, "grant_direct", grant)

    result = await neis_attendance.confirm_attendance(
        conn,
        actor,
        redis,
        AttendanceConfirm(
            preview_token=preview.preview_token,
            item_id=7,
            score_mode="PERFECT_OR_DEDUCT",
            perfect_score=Decimal("20.00"),
            unexcused_absence_penalty=Decimal(5),
            unexcused_late_penalty=Decimal(2),
        ),
        "127.0.0.1",
    )
    assert result.saved_count == 1
    assert result.granted_count == 1
    assert grant.await_args.args[2].score == Decimal("20.00")
    conn.commit.assert_awaited_once()


async def test_confirm_attendance_rejects_expired_or_wrong_owner(monkeypatch):
    actor = SimpleNamespace(uuid="teacher-a", role="teacher")
    monkeypatch.setattr(neis_attendance, "consume_one_time_key", AsyncMock(return_value=None))
    with pytest.raises(AppException) as exc:
        await neis_attendance.confirm_attendance(
            MagicMock(), actor, MagicMock(), AttendanceConfirm(preview_token="t" * 32), None
        )
    assert exc.value.error_code == ErrorCode.NOT_FOUND

    monkeypatch.setattr(
        neis_attendance,
        "consume_one_time_key",
        AsyncMock(return_value=json.dumps({"owner": "other-user", "year_id": 1})),
    )
    with pytest.raises(AppException) as exc2:
        await neis_attendance.confirm_attendance(
            MagicMock(), actor, MagicMock(), AttendanceConfirm(preview_token="t" * 32), None
        )
    assert exc2.value.error_code == ErrorCode.FORBIDDEN


async def test_list_attendance_enforces_student_scope():
    cur = MagicMock()
    cur.execute = AsyncMock()
    cur.fetchone = AsyncMock(return_value={"year_id": 1, "year": 2026})
    cur.fetchall = AsyncMock(return_value=[])
    conn = MagicMock()
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)

    student_actor = SimpleNamespace(uuid="stu-1", role="student", student_id=101)
    with pytest.raises(AppException) as exc:
        await neis_attendance.list_attendance(conn, student_actor, student_id=999)
    assert exc.value.error_code == ErrorCode.FORBIDDEN

    rows = await neis_attendance.list_attendance(conn, student_actor, student_id=101)
    assert rows == []


async def test_confirm_attendance_deducts_early_leave_and_result(monkeypatch):
    conn = MagicMock()
    conn.autocommit = AsyncMock()
    conn.commit = AsyncMock()
    conn.rollback = AsyncMock()
    cur = MagicMock()
    cur.execute = AsyncMock()
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)

    monkeypatch.setattr(neis_attendance, "academic_year", AsyncMock(return_value={"year_id": 1, "year": 2026}))
    monkeypatch.setattr(
        neis_attendance,
        "consume_one_time_key",
        AsyncMock(
            return_value=json.dumps(
                {
                    "owner": "admin-u",
                    "year_id": 1,
                    "year": 2026,
                    "semester": 1,
                    "grade": 1,
                    "class_no": 1,
                    "items": [
                        {
                            "row_number": 1,
                            "student_id": 101,
                            "student_uid": "20261101",
                            "grade": 1,
                            "class_no": 1,
                            "number": 1,
                            "name": "홍길동",
                            "school_days": 90,
                            "absence_illness": 0,
                            "absence_unexcused": 2,
                            "absence_other": 0,
                            "tardy_illness": 0,
                            "tardy_unexcused": 1,
                            "tardy_other": 0,
                            "early_leave_illness": 0,
                            "early_leave_unexcused": 2,
                            "early_leave_other": 0,
                            "result_illness": 0,
                            "result_unexcused": 2,
                            "result_other": 0,
                            "remarks": None,
                        }
                    ],
                }
            )
        ),
    )
    monkeypatch.setattr(neis_attendance, "record_audit_log", AsyncMock())
    grant = AsyncMock()
    monkeypatch.setattr(neis_attendance, "grant_direct", grant)
    actor = SimpleNamespace(uuid="admin-u", role="admin", teachers_id=None, delegated_permissions=[])
    result = await neis_attendance.confirm_attendance(
        conn,
        actor,
        MagicMock(),
        AttendanceConfirm(
            preview_token="p" * 32,
            item_id=7,
            score_mode="PERFECT_OR_DEDUCT",
            perfect_score=Decimal("10.00"),
            unexcused_absence_penalty=Decimal("1.00"),
            unexcused_late_penalty=Decimal("0.20"),
        ),
        "127.0.0.1",
    )
    assert result.granted_count == 1
    assert grant.await_args.args[2].score == Decimal("7.00")


async def test_confirm_attendance_overwrites_year_records_without_semester_split(monkeypatch):
    executed_sqls: list[tuple[str, tuple]] = []

    async def _track_execute(sql, params=()):
        executed_sqls.append((sql, params))

    conn = MagicMock()
    conn.autocommit = AsyncMock()
    conn.commit = AsyncMock()
    conn.rollback = AsyncMock()
    cur = MagicMock()
    cur.execute = AsyncMock(side_effect=_track_execute)
    cur.fetchall = AsyncMock(
        return_value=[
            {"student_id": 101, "student_uid": "20261301", "grade": 1, "class_no": 3, "number": 1, "name": "강승곤"},
        ]
    )
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)

    store: dict[str, str] = {}
    redis = MagicMock()
    redis.setex = AsyncMock(side_effect=lambda k, ttl, v: store.__setitem__(k, v))

    monkeypatch.setattr(neis_attendance, "academic_year", AsyncMock(return_value={"year_id": 1, "year": 2026}))
    actor = SimpleNamespace(uuid="admin-u", role="admin", teachers_id=None, delegated_permissions=[])

    # Even if semester=2 is passed by an older client, preview normalizes to 1
    preview = await neis_attendance.preview_attendance(
        conn, actor, redis, _build_attendance_xlsx(), semester=2, year=2026
    )
    assert preview.semester == 1

    monkeypatch.setattr(
        neis_attendance,
        "consume_one_time_key",
        AsyncMock(return_value=store.pop(f"neis_att_preview:{preview.preview_token}")),
    )
    monkeypatch.setattr(neis_attendance, "record_audit_log", AsyncMock())

    result = await neis_attendance.confirm_attendance(
        conn,
        actor,
        redis,
        AttendanceConfirm(preview_token=preview.preview_token, score_mode="NONE"),
        "127.0.0.1",
    )
    assert result.semester == 1
    assert result.saved_count == 1

    delete_calls = [args for sql, args in executed_sqls if "DELETE FROM student_attendance" in sql]
    insert_calls = [args for sql, args in executed_sqls if "INSERT INTO student_attendance" in sql]
    assert delete_calls == [(101, 1)]
    assert len(insert_calls) == 1
    assert insert_calls[0][0:3] == (101, 1, 1)


async def test_cumulative_status_deduplicates_attendance_by_year(monkeypatch):
    from services import student_cumulative_status

    class _FakeCur:
        def __init__(self):
            self._idx = 0

        async def execute(self, sql, params=()):
            self._last_sql = sql

        async def fetchall(self):
            sql = self._last_sql
            if "FROM student_academic_records" in sql:
                return [{"year_id": 1, "year": 2026, "grade": 2, "class_no": 1, "number": 1, "name": "홍길동"}]
            if "FROM certification_areas" in sql:
                return [
                    {"area_id": 1, "name": "직업기초능력", "max_score": Decimal(40)},
                    {"area_id": 2, "name": "전문기술역량", "max_score": Decimal(120)},
                    {"area_id": 3, "name": "인성/직업의식", "max_score": Decimal(80)},
                    {"area_id": 4, "name": "인문학적 소양", "max_score": Decimal(80)},
                    {"area_id": 5, "name": "외국어 능력", "max_score": Decimal(80)},
                ]
            if "FROM evaluation_item_groups" in sql:
                return []
            if "FROM evaluation_submissions" in sql:
                return []
            if "FROM merit_demerit_records" in sql:
                return []
            if "FROM volunteer_records" in sql:
                return []
            if "FROM student_attendance" in sql:
                # Simulate legacy DB having 2 rows for year_id=1 (ordered newest first)
                return [
                    {"year_id": 1, "absence_unexcused": 1, "tardy_unexcused": 0, "early_leave_unexcused": 0, "result_unexcused": 0},
                    {"year_id": 1, "absence_unexcused": 5, "tardy_unexcused": 0, "early_leave_unexcused": 0, "result_unexcused": 0},
                ]
            return []

        async def fetchone(self):
            return None

    conn = MagicMock()
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=_FakeCur())
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)

    monkeypatch.setattr(student_cumulative_status, "load_thresholds", AsyncMock(return_value=[]))
    captured: dict[str, object] = {}

    def _fake_calc(*args, **kwargs):
        captured["attendance_records"] = kwargs.get("attendance_records")
        return {
            "totalScore": 0.0,
            "areas": [],
            "activeDemerits": 0.0,
            "netDemeritsExact": 0.0,
            "canPrintEvaluation": False,
            "graduationCertEligible": False,
            "requiredVolunteerHours": 85.0,
            "cumulativeVolunteerHours": 0.0,
            "volunteerRequirementMet": False,
            "demeritRequirementMet": True,
        }

    monkeypatch.setattr(student_cumulative_status, "calculate_cumulative_certification", _fake_calc)
    records = [{"year_id": 1, "year": 2026, "grade": 2, "class_no": 1, "number": 1, "name": "홍길동"}]
    await student_cumulative_status.load_cumulative_status(conn, 101, records, include_yearly_summary=False)
    assert len(captured["attendance_records"]) == 1
    assert captured["attendance_records"][0]["absence_unexcused"] == 1


async def test_list_attendance_deduplicates_legacy_semesters_when_semester_omitted():
    cur = MagicMock()
    cur.execute = AsyncMock()
    cur.fetchone = AsyncMock(return_value={"year_id": 1, "year": 2026})
    cur.fetchall = AsyncMock(
        return_value=[
            {
                "attendance_id": 20,
                "student_id": 101,
                "student_uid": "20261301",
                "student_name": "강승곤",
                "year": 2026,
                "semester": 2,
                "grade": 1,
                "class_no": 3,
                "number": 1,
                "school_days": 159,
                "absence_illness": 0,
                "absence_unexcused": 1,
                "absence_other": 0,
                "tardy_illness": 0,
                "tardy_unexcused": 0,
                "tardy_other": 0,
                "early_leave_illness": 0,
                "early_leave_unexcused": 0,
                "early_leave_other": 0,
                "result_illness": 0,
                "result_unexcused": 0,
                "result_other": 0,
                "remarks": None,
                "updated_at": None,
            },
            {
                "attendance_id": 10,
                "student_id": 101,
                "student_uid": "20261301",
                "student_name": "강승곤",
                "year": 2026,
                "semester": 1,
                "grade": 1,
                "class_no": 3,
                "number": 1,
                "school_days": 93,
                "absence_illness": 0,
                "absence_unexcused": 0,
                "absence_other": 0,
                "tardy_illness": 0,
                "tardy_unexcused": 0,
                "tardy_other": 0,
                "early_leave_illness": 0,
                "early_leave_unexcused": 0,
                "early_leave_other": 0,
                "result_illness": 0,
                "result_unexcused": 0,
                "result_other": 0,
                "remarks": None,
                "updated_at": None,
            },
        ]
    )
    conn = MagicMock()
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)

    admin_actor = SimpleNamespace(uuid="admin-u", role="admin")
    rows = await neis_attendance.list_attendance(conn, admin_actor, year=2026)
    assert len(rows) == 1
    assert rows[0].attendance_id == 20
    assert rows[0].school_days == 159
