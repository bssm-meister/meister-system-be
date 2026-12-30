"""실제 학교 NEIS 학교생활기록부 봉사활동상황 Excel 자동 감지·파싱·미리보기·확정 테스트."""

import json
from datetime import date
from decimal import Decimal

import openpyxl
import pytest
from test_volunteer_awards import AwardConn, AwardCursor

from core.authorization import Actor
from core.exceptions import AppException
from schemas.volunteer_imports import ImportConfirm, ImportRow, NeisVolunteerRow
from services import volunteer_imports
from services.volunteer_excel_parser import HEADERS, parse_excel

pytestmark = pytest.mark.security


def _neis_header():
    return [
        "번 호",
        "성  명",
        "학 년",
        "일자 또는 기간",
        "장소 또는 주관기관명",
        "활 동 내 용",
        "시간",
        "누계시간(학년별)",
        "누계시간(전체)",
    ]


def _make_neis_book(path, *, extra_rows=None, formula_cell=None, hyperlink_cell=None):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append([None] * 11)
    ws.append([None, None, None, None, "학교생활기록부 봉사활동상황"])
    ws.append(["공업계 공통과정(전문계) 1학년 3반", None, None, None, None, None, "사용자명 : 홍길동"])
    ws.append(_neis_header())
    # Empty student row -> must be skipped
    ws.append([1, "강승곤", 1, None, None, None, None, None, None])
    # Student with single-day and range rows + cedilla comma + (학교)/(개인)
    ws.append([
        15,
        "차한별",
        1,
        "2026.03.03. - 2026.07.15.",
        "(학교)부산소프트웨어마이스터고등학교",
        "식생활교육관 도우미",
        5,
        5,
        5,
    ])
    # Page break footer row (blank A-F, col G/H/I "1 / 6", col K school name)
    ws.append([None, None, None, None, None, None, 1, "/", 6, None, "부산소프트웨어마이스터고등학교"])
    # Repeating header row after page break
    ws.append(_neis_header())
    # Continuation row right after page break (carries forward 15 / 차한별 / 1)
    ws.append([
        None,
        None,
        None,
        "2026.05.08. - 2026.05.10.",
        "(개인)세대공감창의놀이터",
        "행사 지원\u00b8안전 지도\u00b8정리",
        18,
        23,
        23,
    ])
    # Single-day continuation row
    ws.append([
        None,
        None,
        None,
        "2026.05.09.",
        "(개인)지역도서관",
        "도서 정리",
        2,
        25,
        25,
    ])
    for row in extra_rows or []:
        ws.append(row)
    ws.append([None, None, None, None, None, None, 2, "/", 6, None, "부산소프트웨어마이스터고등학교"])
    if formula_cell:
        ws[formula_cell] = "=1+1"
    if hyperlink_cell:
        ws[hyperlink_cell].hyperlink = "https://example.invalid"
    wb.save(path)
    wb.close()


def test_parse_neis_real_format_carry_forward_and_normalization(tmp_path):
    p = tmp_path / "neis_vol.xlsx"
    _make_neis_book(p)
    total, valid, errors = parse_excel(p)
    assert total == 3
    assert errors == []
    assert len(valid) == 3

    items = [item for _, item in valid]
    assert all(isinstance(i, NeisVolunteerRow) for i in items)

    first, second, third = items
    assert (first.grade, first.class_no, first.number, first.name) == (1, 3, 15, "차한별")
    assert first.location_type == "INSCHOOL"
    assert first.organization == "부산소프트웨어마이스터고등학교"
    assert first.start_date == date(2026, 3, 3)
    assert first.activity_date == date(2026, 7, 15)
    assert first.is_range is True
    assert first.approved_hours == Decimal(5)
    assert first.confirmation_number.startswith("NEIS-")

    # Carry-forward worked across page break footer + repeated header
    assert (second.grade, second.class_no, second.number, second.name) == (1, 3, 15, "차한별")
    assert second.location_type == "OUTSCHOOL"
    assert second.organization == "세대공감창의놀이터"
    assert second.activity_content == "행사 지원, 안전 지도, 정리"
    assert second.title == "행사 지원, 안전 지도, 정리"
    assert second.start_date == date(2026, 5, 8)
    assert second.activity_date == date(2026, 5, 10)
    assert second.is_range is True
    assert second.approved_hours == Decimal(18)

    assert (third.grade, third.class_no, third.number, third.name) == (1, 3, 15, "차한별")
    assert third.location_type == "OUTSCHOOL"
    assert third.organization == "지역도서관"
    assert third.start_date == date(2026, 5, 9)
    assert third.activity_date == date(2026, 5, 9)
    assert third.is_range is False
    assert third.approved_hours == Decimal(2)

    # Re-parsing produces identical confirmation keys for duplicate detection
    _, valid2, _ = parse_excel(p)
    assert [i.confirmation_number for _, i in valid2] == [i.confirmation_number for i in items]


def test_parse_neis_rejects_excessive_range_hours_and_formulas(tmp_path):
    p_bad_hours = tmp_path / "neis_over.xlsx"
    _make_neis_book(
        p_bad_hours,
        extra_rows=[
            [None, None, None, "2026.05.08. - 2026.05.10.", "(학교)테스트고", "과다 시간", 25, 50, 50],
            [None, None, None, "2026.05.11.", "(학교)테스트고", "일일 초과", 9, 59, 59],
        ],
    )
    total, valid, errors = parse_excel(p_bad_hours)
    assert total == 5
    assert len(valid) == 3
    assert [e["reason"] for e in errors] == ["INVALID_ROW", "INVALID_ROW"]

    p_formula = tmp_path / "neis_formula.xlsx"
    _make_neis_book(p_formula, formula_cell="K7")
    with pytest.raises(AppException):
        parse_excel(p_formula)

    p_link = tmp_path / "neis_link.xlsx"
    _make_neis_book(p_link, hyperlink_cell="F6")
    with pytest.raises(AppException):
        parse_excel(p_link)


def test_standard_template_backward_compatible_and_keeps_col_limit(tmp_path):
    p = tmp_path / "std.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(HEADERS[:6])
    ws.append(["202600001", "CONF-1", "환경정화", "센터", date(2026, 5, 9), 2])
    wb.save(p)
    wb.close()
    total, valid, errors = parse_excel(p)
    assert total == 1 and not errors
    assert isinstance(valid[0][1], ImportRow)

    p_wide = tmp_path / "std_wide.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append((*HEADERS, "extra"))
    ws.append(["u", "c", "t", "o", date(2026, 5, 9), 1, False, False, None, "bad"])
    wb.save(p_wide)
    wb.close()
    with pytest.raises(AppException):
        parse_excel(p_wide)


def test_parse_excel_allows_over_15_cols_with_trailing_blanks_and_wide_neis(tmp_path):
    # 1) 표준 템플릿에 서식용 빈 열(18열까지 None)이 붙어 있어도 정상 파싱
    p_std_padded = tmp_path / "std_padded.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append((*HEADERS[:6], None, None, None, None, None, None, None, None, None, None, None, None))
    ws.append(["202600001", "CONF-2", "환경정화", "센터", date(2026, 5, 9), 2] + [None] * 12)
    wb.save(p_std_padded)
    wb.close()
    total, valid, errors = parse_excel(p_std_padded)
    assert total == 1 and not errors
    assert isinstance(valid[0][1], ImportRow)

    # 2) 15열을 초과하는 병합·레이아웃 열이 포함된 NEIS 봉사활동상황도 정상 파싱
    p_neis_wide = tmp_path / "neis_wide.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["학교생활기록부 봉사활동상황"] + [None] * 19)
    ws.append(["1학년 2반"] + [None] * 19)
    ws.append(["번호", "성명", "학년", None, "일자 또는 기간", None, "장소 또는 주관기관명", None, "활동내용", None, "시간"] + [None] * 9)
    ws.append([1, "홍길동", 1, None, "2026.05.09.", None, "(학교)본교", None, "교내 환경정화", None, 2] + [None] * 9)
    wb.save(p_neis_wide)
    wb.close()
    total2, valid2, errors2 = parse_excel(p_neis_wide)
    assert total2 == 1 and not errors2
    assert isinstance(valid2[0][1], NeisVolunteerRow)

    # 표준 템플릿에 공백 문자열만 있는 행이 있어도 빈 행으로 무시해야 한다.
    p_std_ws = tmp_path / "std_ws.xlsx"
    wb_std_ws = openpyxl.Workbook()
    ws_std_ws = wb_std_ws.active
    ws_std_ws.append(list(HEADERS))
    ws_std_ws.append(["S20260001", "C-2", "환경 정화", "구청", date(2026, 4, 1), 2])
    ws_std_ws.append(["   ", "", None])
    wb_std_ws.save(p_std_ws)
    wb_std_ws.close()
    total3, valid3, errors3 = parse_excel(p_std_ws)
    assert total3 == 1 and len(valid3) == 1 and not errors3


class NeisImportCursor(AwardCursor):
    async def executemany(self, sql, entries):
        for params in entries:
            await self.execute(sql, params)

    async def execute(self, sql, params=()):
        norm = " ".join(sql.upper().split())
        state = self.conn.state
        self._results, self.rowcount = [], 0
        if "SELECT T.TEACHERS_ID FROM TEACHERS T JOIN TEACHER_DELEGATED_PERMISSIONS" in norm:
            self._results = [{"teachers_id": params[1]}]
        elif "SELECT YEAR_ID, YEAR, STATUS FROM ACADEMIC_YEARS" in norm:
            self._results = [dict(y) for y in state.academic_years if y["status"] == "ACTIVE"][:1]
        elif "WHERE SAR.YEAR_ID=%S AND SAR.GRADE=%S AND SAR.`CLASS`=%S AND SAR.NUMBER=%S AND S.NAME=%S" in norm:
            yid, grade, class_no, number, name = params
            self._results = [
                {"student_id": s["student_id"]}
                for s in state.students
                if s["name"] == name
                and not s["is_deleted"]
                and s["enrollment_status"] in {"ENROLLED", "RETAINED"}
                and any(
                    ar["student_id"] == s["student_id"]
                    and ar["year_id"] == yid
                    and ar["grade"] == grade
                    and ar["class"] == class_no
                    and ar["number"] == number
                    and ar["record_status"] in {"ACTIVE", "RETAINED", "TRANSFERRED_IN"}
                    for ar in state.student_academic_records
                )
            ]
        elif "FROM JSON_TABLE" in norm and "DAY_KEY" in norm:
            for sid, day in json.loads(params[0]):
                student = next(s for s in state.students if s["student_id"] == sid)
                self._results.append(
                    {"sid": sid, "day_key": date.fromisoformat(day), "student_uid": student["student_uid"], "hours": 0}
                )
        elif "SELECT FINGERPRINT FROM VOLUNTEER_IMPORT_ENTRIES" in norm:
            self._results = [
                {"fingerprint": fp} for fp in getattr(state, "import_fps", set()) if fp == params[0]
            ]
        elif "INSERT INTO VOLUNTEER_IMPORT_ENTRIES" in norm:
            fps = getattr(state, "import_fps", None)
            if fps is None:
                fps = set()
                state.import_fps = fps
            if params[0] in fps:
                from asyncmy.errors import IntegrityError

                raise IntegrityError(1062, "Duplicate entry")
            fps.add(params[0])
            self.rowcount = 1
        else:
            return await super().execute(sql, params)
        self.conn.queries.append(norm)


class NeisImportConn(AwardConn):
    def cursor(self, *args, **kwargs):
        return NeisImportCursor(self)


class DummyRedis:
    def __init__(self):
        self.store = {}

    async def setex(self, key, ttl, value):
        self.store[key] = value

    async def get(self, key):
        return self.store.get(key)

    async def delete(self, key):
        self.store.pop(key, None)


async def test_neis_preview_confirm_and_duplicate_detection(tmp_path, db_state, monkeypatch):
    # Add grade 1 class 3 #15 차한별 to db_state
    user_uuid = "99999999-9999-9999-9999-999999999999"
    db_state.users.append({
        "uuid": user_uuid,
        "id": "s1315",
        "email": "s1315@bssm.hs.kr",
        "role": 0,
        "is_deleted": False,
        "must_change_password": False,
    })
    db_state.students.append({
        "student_id": 515,
        "uuid": user_uuid,
        "student_uid": "202601315",
        "name": "차한별",
        "enrollment_status": "ENROLLED",
        "is_deleted": False,
        "retention_until": None,
    })
    db_state.student_academic_records.append({
        "student_id": 515,
        "year_id": 1,
        "grade": 1,
        "class": 3,
        "number": 15,
        "record_status": "ACTIVE",
    })
    db_state.volunteer_records.clear()
    db_state.notifications.clear()
    db_state.import_fps = set()

    admin_u = next(u for u in db_state.users if u["id"] == "admin01")
    actor = Actor(
        uuid=admin_u["uuid"], id="admin01", name="Admin", role="admin", role_code=2, teachers_id=None
    )
    conn = NeisImportConn(db_state)
    redis = DummyRedis()

    p = tmp_path / "neis_real.xlsx"
    _make_neis_book(p)
    total, items, errors = parse_excel(p)
    assert total == 3 and not errors

    # Confirm via service directly using the same payload shape preview() stores
    token = "a" * 64
    accepted = [
        {"row": rn, "student_id": 515, "kind": "NEIS_SCHOOL_RECORD", "item": item.model_dump(mode="json")}
        for rn, item in items
    ]
    key = f"partc:volunteer:preview:{actor.uuid}:{token}"
    await redis.setex(
        key,
        600,
        json.dumps(
            {
                "owner": actor.uuid,
                "purpose": "VOLUNTEER_IMPORT",
                "year_id": 1,
                "source": "EXCEL_NEIS",
                "items": accepted,
                "errors": 0,
            },
            ensure_ascii=False,
        ),
    )

    async def fake_consume(r, k):
        return r.store.pop(k, None)

    monkeypatch.setattr(volunteer_imports, "consume_one_time_key", fake_consume)
    res = await volunteer_imports.confirm(conn, actor, ImportConfirm(preview_token=token), redis)
    assert res.applied_count == 3
    assert len(db_state.volunteer_records) == 3

    by_org = {r["organization"]: r for r in db_state.volunteer_records}
    assert by_org["부산소프트웨어마이스터고등학교"]["location_type"] == "INSCHOOL"
    assert by_org["세대공감창의놀이터"]["location_type"] == "OUTSCHOOL"
    assert by_org["세대공감창의놀이터"]["approved_hours"] == Decimal(18)
    assert by_org["세대공감창의놀이터"]["activity_content"] == "행사 지원, 안전 지도, 정리"
    assert "NEIS 공식 기간(2026-05-08~2026-05-10)" == by_org["세대공감창의놀이터"]["special_reason"]
    assert by_org["지역도서관"]["approved_hours"] == Decimal(2)
    assert all(r["source"] == "EXCEL_NEIS" for r in db_state.volunteer_records)

    # Re-confirming identical NEIS rows flags duplicate CONFLICT via fingerprint
    token2 = "b" * 64
    await redis.setex(
        f"partc:volunteer:preview:{actor.uuid}:{token2}",
        600,
        json.dumps(
            {
                "owner": actor.uuid,
                "purpose": "VOLUNTEER_IMPORT",
                "year_id": 1,
                "source": "EXCEL_NEIS",
                "items": accepted[:1],
                "errors": 0,
            },
            ensure_ascii=False,
        ),
    )
    with pytest.raises(AppException) as exc_info:
        await volunteer_imports.confirm(conn, actor, ImportConfirm(preview_token=token2), redis)
    assert exc_info.value.error_code.value == "CONFLICT"
    assert len(db_state.volunteer_records) == 3
