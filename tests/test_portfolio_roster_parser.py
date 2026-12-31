"""Tests for promotion roster and account-import parsing without student_uid."""

from __future__ import annotations

from io import BytesIO

import pytest
from openpyxl import Workbook

from core.exceptions import AppException, ErrorCode
from services.account_imports import parse_accounts
from services.promotion_roster import parse_roster

PORTFOLIO_HEADERS = [
    "이름",
    "현재학년",
    "현재반",
    "현재번호",
    "이메일",
    "학과",
    "학년",
    "반",
    "번호",
    "성별",
    "생년월일",
    "학생휴대폰",
    "보호자이름(1)",
    "보호자연락처(1)",
    "보호자관계(1)",
]


def _make_xlsx(*rows) -> bytes:
    wb = Workbook()
    ws = wb.active
    for row in rows:
        ws.append(row)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _portfolio_row(
    name="구민준",
    cur_grade=1,
    cur_class=1,
    cur_number=1,
    email="gu@bssm.hs.kr",
    dept="공통과정",
    grade=2,
    class_no=1,
    number=1,
    gender="남",
    birth="20100301",
    phone="01012345678",
    g1_name="구부모",
    g1_phone="01099998888",
    g1_rel="부",
):
    return [
        name,
        cur_grade,
        cur_class,
        cur_number,
        email,
        dept,
        grade,
        class_no,
        number,
        gender,
        birth,
        phone,
        g1_name,
        g1_phone,
        g1_rel,
    ]


def test_parse_roster_accepts_portfolio_with_name_seat_and_drops_pii():
    data = _make_xlsx(
        PORTFOLIO_HEADERS,
        _portfolio_row(name="구민준", cur_grade=1, cur_class=1, cur_number=1, email="gu@bssm.hs.kr", dept="공통과정", grade=2, class_no=1, number=1),
        _portfolio_row(name="이서연(1)", cur_grade=1, cur_class=2, cur_number=3, email="lee@bssm.hs.kr", dept="소프트웨어개발과", grade=2, class_no=1, number=7),
    )
    roster = parse_roster(data)
    assert set(roster) == {(1, 1, 1), (1, 2, 3)}
    first = roster[(1, 1, 1)]
    assert first.name == "구민준"
    assert first.email == "gu@bssm.hs.kr"
    assert first.department == "공통과정"
    assert (first.grade, first.class_no, first.number) == (2, 1, 1)
    assert roster[(1, 2, 3)].name == "이서연"


def test_parse_roster_accepts_student_number_matching():
    data = _make_xlsx(
        ["이름", "학번", "학년", "반", "번호", "학과"],
        ["홍길동", "1105", 2, 1, 5, "소프트웨어개발과"],
        ["김영희", 10212, 3, 2, 12, "임베디드소프트웨어과"],
    )
    roster = parse_roster(data)
    assert set(roster) == {(1, 1, 5), (1, 2, 12)}
    assert roster[(1, 1, 5)].department == "소프트웨어개발과"
    assert roster[(1, 2, 12)].grade == 3


@pytest.mark.security
@pytest.mark.parametrize("bad_col_index", [9, 10, 11, 12, 14])
def test_parse_roster_rejects_formula_injection_in_ignored_pii_columns(bad_col_index):
    row = _portfolio_row()
    row[bad_col_index] = "=CMD|' /C calc'!A0"
    data = _make_xlsx(PORTFOLIO_HEADERS, row)
    with pytest.raises(AppException) as err:
        parse_roster(data)
    assert err.value.error_code == ErrorCode.VALIDATION_ERROR


@pytest.mark.security
def test_parse_roster_rejects_duplicates_and_unknown_or_missing_headers():
    # Duplicate current seat
    with pytest.raises(AppException):
        parse_roster(
            _make_xlsx(
                PORTFOLIO_HEADERS,
                _portfolio_row(cur_grade=1, cur_class=1, cur_number=1, email="a@b.kr", number=1),
                _portfolio_row(cur_grade=1, cur_class=1, cur_number=1, email="b@b.kr", number=2),
            )
        )
    # Duplicate next seat
    with pytest.raises(AppException):
        parse_roster(
            _make_xlsx(
                PORTFOLIO_HEADERS,
                _portfolio_row(cur_number=1, email="a@b.kr", grade=2, class_no=1, number=1),
                _portfolio_row(cur_number=2, email="b@b.kr", grade=2, class_no=1, number=1),
            )
        )
    # Duplicate email
    with pytest.raises(AppException):
        parse_roster(
            _make_xlsx(
                PORTFOLIO_HEADERS,
                _portfolio_row(cur_number=1, email="dup@b.kr", number=1),
                _portfolio_row(cur_number=2, email="dup@b.kr", number=2),
            )
        )
    # Unknown arbitrary column rejected
    with pytest.raises(AppException):
        parse_roster(_make_xlsx([*PORTFOLIO_HEADERS, "임의열"], [*_portfolio_row(), "x"]))
    # Missing required name column
    with pytest.raises(AppException):
        parse_roster(_make_xlsx(["학번", "학과", "학년", "반", "번호"], ["1101", "공통과정", 2, 1, 1]))


def test_parse_accounts_supports_portfolio_without_id_or_email():
    headers = ["이름", "학과", "학년", "반", "번호", "성별", "생년월일"]
    row = ["구민준(1)", "공통과정", 1, 1, 1, "남", "20100301"]
    parsed = parse_accounts(_make_xlsx(headers, row), student=True)
    assert len(parsed) == 1
    item = parsed[0]
    assert item.name == "구민준"
    assert item.id == "pre_1-1-1"
    assert item.email == "pending-1-1-1@pending.local"
    assert (item.grade, item.class_no, item.number) == (1, 1, 1)


def test_parse_accounts_accepts_portfolio_with_id_and_email_and_ignores_extra_pii():
    headers = ["이름", "학과", "학년", "반", "번호", "성별", "아이디", "이메일", "입학년도"]
    row = ["구민준", "공통과정", 1, 1, 1, "남", "s2026001", "s2026001@bssm.hs.kr", 2026]
    parsed = parse_accounts(_make_xlsx(headers, row), student=True)
    assert len(parsed) == 1
    assert parsed[0].id == "s2026001"
    assert parsed[0].name == "구민준"
    assert parsed[0].email == "s2026001@bssm.hs.kr"
    assert parsed[0].admission_year == 2026
    assert (parsed[0].grade, parsed[0].class_no, parsed[0].number) == (1, 1, 1)


@pytest.mark.security
def test_parse_accounts_rejects_formula_in_ignored_portfolio_pii_and_unknown_col():
    headers = ["이름", "학과", "학년", "반", "번호", "보호자이름(1)", "아이디", "이메일"]
    bad_row = ["구민준", "공통과정", 1, 1, 1, "@SUM(1,2)", "s2026001", "s2026001@bssm.hs.kr"]
    with pytest.raises(AppException) as err:
        parse_accounts(_make_xlsx(headers, bad_row), student=True)
    assert err.value.error_code == ErrorCode.INVALID_FILE_TYPE

    with pytest.raises(AppException):
        parse_accounts(
            _make_xlsx([*headers, "임의열"], ["구민준", "공통과정", 1, 1, 1, "구부모", "s2026001", "s2026001@bssm.hs.kr", "x"]),
            student=True,
        )


def test_parse_accounts_scopes_portfolio_placeholder_by_year():
    headers = ["이름", "학과", "학년", "반", "번호"]
    row = ["구민준", "공통과정", 1, 1, 1]
    parsed_2026 = parse_accounts(_make_xlsx(headers, row), student=True, year=2026)
    parsed_2027 = parse_accounts(_make_xlsx(headers, row), student=True, year=2027)
    assert parsed_2026[0].id == "pre_2026-1-1-1"
    assert parsed_2026[0].email == "pending-2026-1-1-1@pending.local"
    assert parsed_2027[0].id == "pre_2027-1-1-1"
    assert parsed_2027[0].email == "pending-2027-1-1-1@pending.local"
    assert parsed_2026[0].email != parsed_2027[0].email


def test_student_number_cross_checks_partial_seat_fields():
    from datetime import date
    from decimal import Decimal

    from pydantic import ValidationError

    from schemas.promotions import RosterRow
    from schemas.volunteer_imports import ImportRow

    with pytest.raises(ValidationError):
        RosterRow(
            name="홍길동",
            student_number="1101",
            current_class=2,
            current_number=9,
            grade=2,
            class_no=1,
            number=1,
        )
    with pytest.raises(ValidationError):
        ImportRow(
            name="홍길동",
            student_number="1101",
            class_no=2,
            number=9,
            confirmation_number="C1",
            title="봉사",
            organization="기관",
            activity_date=date(2026, 3, 2),
            approved_hours=Decimal("1.0"),
        )

