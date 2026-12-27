from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from openpyxl import Workbook
from pydantic import ValidationError

from core.exceptions import AppException, ErrorCode
from schemas.neis_excel import GradeImportConfirm
from schemas.teacher_direct_grant import DirectGrantView
from services import neis_grades
from services.neis_excel_parser import parse_neis_grades


def _build_grades_xlsx(*, formula: str | None = None) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(["학기말 성적 종합일람표"])
    ws.append([])
    ws.append(["2026학년도 1학기 주간 공업계 1학년 공통과정(전문계) 3반 담임교사 : (조유진) 인"])
    ws.append(["번호", "성명", "교과목", "공통수학1(3)", "공통영어1(3)", "체육1(2)"])
    ws.append([None, None, "과목평균", 70.5, 80.2, 90.0])
    ws.append([None, None, "성취도별 분포비율", "A(20) B(30)", "A(30) B(40)", "A(50) B(50)"])
    # Student 1: full scores (PE has blank rank_grade)
    ws.append([1, "강승곤", "합계(원점수)", "80.00(80)", "90.00(90)", "95.00(95)"])
    ws.append([None, None, "성취도", "B", "A", "A"])
    ws.append([None, None, "석차등급", 3, 2, None])
    ws.append([None, None, "석차", 20, 10, None])
    ws.append([None, None, "수강자수", 64, 64, 64])
    # Student 2: all blank (e.g. transferred / ungraded)
    ws.append([2, "박지민", "합계(원점수)", None, None, None])
    ws.append([None, None, "성취도", None, None, None])
    ws.append([None, None, "석차등급", None, None, None])
    ws.append([None, None, "석차", None, None, None])
    ws.append([None, None, "수강자수", None, None, None])
    ws.append(["※ 성취도는 절대평가 기준입니다."])
    ws.append(["1 / 1 부산소프트웨어마이스터고등학교"])
    if formula is not None:
        ws["D1"] = formula
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_parse_grades_extracts_metadata_subjects_and_blocks():
    parsed = parse_neis_grades(_build_grades_xlsx())
    assert parsed["detected_year"] == 2026
    assert parsed["detected_semester"] == 1
    assert parsed["grade"] == 1
    assert parsed["class_no"] == 3
    assert parsed["subjects"] == [
        {"name": "공통수학1", "credits": 3, "has_rank_grade": True},
        {"name": "공통영어1", "credits": 3, "has_rank_grade": True},
        {"name": "체육1", "credits": 2, "has_rank_grade": False},
    ]
    assert len(parsed["students"]) == 2
    s1, s2 = parsed["students"]
    assert s1["has_scores"] is True
    assert s1["scores"][0]["raw_score"] == 80.0
    assert s1["scores"][0]["achievement"] == "B"
    assert s1["scores"][0]["rank_grade"] == 3
    assert s1["scores"][0]["rank"] == 20
    assert s1["scores"][0]["enrolled_count"] == 64
    assert s1["scores"][2]["rank_grade"] is None
    assert s2["has_scores"] is False


@pytest.mark.security
def test_parse_grades_rejects_formula():
    with pytest.raises(AppException) as exc:
        parse_neis_grades(_build_grades_xlsx(formula="=1+1"))
    assert exc.value.error_code == ErrorCode.INVALID_FILE_TYPE


def test_grade_confirm_schema_validations():
    # SUBJECT_RAW requires exactly 1 subject
    with pytest.raises(ValidationError):
        GradeImportConfirm(
            preview_token="t" * 32, item_id=1, metric="SUBJECT_RAW", selected_subjects=["공통수학1", "공통영어1"]
        )
    # ACHIEVEMENT requires mapping
    with pytest.raises(ValidationError):
        GradeImportConfirm(preview_token="t" * 32, item_id=1, metric="ACHIEVEMENT", selected_subjects=["공통수학1"])
    # RANK_GRADE rejects invalid key
    with pytest.raises(ValidationError):
        GradeImportConfirm(
            preview_token="t" * 32,
            item_id=1,
            metric="RANK_GRADE",
            selected_subjects=["공통수학1"],
            rank_grade_scores={"0": Decimal(10)},
        )


def test_compute_student_grade_score_all_metrics():
    subjects = {
        "공통수학1": {"name": "공통수학1", "credits": 3, "has_rank_grade": True},
        "공통영어1": {"name": "공통영어1", "credits": 1, "has_rank_grade": True},
        "체육1": {"name": "체육1", "credits": 2, "has_rank_grade": False},
    }
    student = {
        "scores": [
            {"name": "공통수학1", "raw_score": 80.0, "achievement": "B", "rank_grade": 3},
            {"name": "공통영어1", "raw_score": 100.0, "achievement": "A", "rank_grade": 1},
            {"name": "체육1", "raw_score": 90.0, "achievement": "A", "rank_grade": None},
        ]
    }
    max_s = Decimal("50.00")

    # RAW_AVG (80+100)/2 = 90 -> scaled to max 50 => 45.00
    c1 = GradeImportConfirm(
        preview_token="t" * 32, item_id=1, metric="RAW_AVG",
        selected_subjects=["공통수학1", "공통영어1"], scale_to_max=True,
    )
    assert neis_grades.compute_student_grade_score(student, subjects, c1, max_s) == Decimal("45.00")

    # RAW_WEIGHTED_AVG (80*3 + 100*1)/4 = 85 -> scaled to max 50 => 42.50
    c2 = GradeImportConfirm(
        preview_token="t" * 32, item_id=1, metric="RAW_WEIGHTED_AVG",
        selected_subjects=["공통수학1", "공통영어1"], scale_to_max=True,
    )
    assert neis_grades.compute_student_grade_score(student, subjects, c2, max_s) == Decimal("42.50")

    # SUBJECT_RAW clamped to item_max_score (80 > 50 -> 50.00)
    c3 = GradeImportConfirm(
        preview_token="t" * 32, item_id=1, metric="SUBJECT_RAW",
        selected_subjects=["공통수학1"], scale_to_max=False,
    )
    assert neis_grades.compute_student_grade_score(student, subjects, c3, max_s) == Decimal("50.00")

    # ACHIEVEMENT SUM (A=20, B=15 -> 35.00)
    c4 = GradeImportConfirm(
        preview_token="t" * 32, item_id=1, metric="ACHIEVEMENT",
        selected_subjects=["공통수학1", "공통영어1"],
        achievement_scores={"A": Decimal(20), "B": Decimal(15)},
        achievement_aggregation="SUM",
    )
    assert neis_grades.compute_student_grade_score(student, subjects, c4, max_s) == Decimal("35.00")

    # RANK_GRADE AVG auto-excludes blank rank_grade (체육1) -> avg(3->10, 1->20) = 15.00
    c5 = GradeImportConfirm(
        preview_token="t" * 32, item_id=1, metric="RANK_GRADE",
        selected_subjects=["공통수학1", "공통영어1", "체육1"],
        rank_grade_scores={"1": Decimal(20), "3": Decimal(10)},
        rank_grade_aggregation="AVG",
    )
    assert neis_grades.compute_student_grade_score(student, subjects, c5, max_s) == Decimal("15.00")


async def test_preview_and_confirm_grades_creates_batch_and_skips_empty(monkeypatch):
    conn = MagicMock()
    conn.autocommit = AsyncMock()
    conn.commit = AsyncMock()
    conn.rollback = AsyncMock()
    cur = MagicMock()
    cur.execute = AsyncMock()
    cur.lastrowid = 77
    cur.fetchall = AsyncMock(
        return_value=[
            {"student_id": 101, "student_uid": "20261301", "grade": 1, "class_no": 3, "number": 1, "name": "강승곤"},
            {"student_id": 102, "student_uid": "20261302", "grade": 1, "class_no": 3, "number": 2, "name": "박지민"},
        ]
    )
    cur.fetchone = AsyncMock(
        return_value={"is_active": True, "is_temporary": False, "max_score": Decimal("30.00")}
    )
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)

    store: dict[str, str] = {}
    redis = MagicMock()
    redis.setex = AsyncMock(side_effect=lambda k, ttl, v: store.__setitem__(k, v))

    monkeypatch.setattr(neis_grades, "academic_year", AsyncMock(return_value={"year_id": 1, "year": 2026}))
    actor = SimpleNamespace(uuid="admin-u", role="admin", teachers_id=None, delegated_permissions=[])

    preview = await neis_grades.preview_grades(
        conn, actor, redis, _build_grades_xlsx(), year=2026, filename="grades.xlsx"
    )
    assert preview.scored_students == 1
    assert preview.empty_students == 1
    assert preview.matched_count == 2

    monkeypatch.setattr(
        neis_grades, "consume_one_time_key",
        AsyncMock(return_value=store.pop(f"neis_grade_preview:{preview.preview_token}")),
    )
    monkeypatch.setattr(neis_grades, "record_audit_log", AsyncMock())
    grant = AsyncMock(return_value=DirectGrantView(submission_id=501, student_id=101, score=25.5))
    monkeypatch.setattr(neis_grades, "grant_direct", grant)

    result = await neis_grades.confirm_grades(
        conn,
        actor,
        redis,
        GradeImportConfirm(
            preview_token=preview.preview_token,
            item_id=5,
            metric="RAW_AVG",
            selected_subjects=["공통수학1", "공통영어1"],
            scale_to_max=True,
        ),
        "127.0.0.1",
    )
    assert result.batch_id == 77
    assert result.success_count == 1
    assert result.skipped_count == 1
    assert result.failed_count == 0
    # (80+90)/2 = 85 -> 85/100 * 30 = 25.50
    assert grant.await_args.args[2].score == Decimal("25.50")
    assert any("submission_import_batches" in call.args[0] for call in cur.execute.await_args_list)
    assert any("NEIS_IMPORT" in call.args[0] for call in cur.execute.await_args_list)
