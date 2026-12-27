"""NEIS 출결상황 및 학기말 성적 종합일람표 Excel(.xlsx) 보안 파서."""

from __future__ import annotations

import re
from io import BytesIO
from typing import Any
from zipfile import BadZipFile

from openpyxl import load_workbook

from core.exceptions import AppException, ErrorCode
from core.security_utils import contains_excel_formula, validate_xlsx_workbook_limits

MAX_NEIS_EXCEL_BYTES = 2 * 1024 * 1024

_CLASS_RE = re.compile(r"(?<!\d)([1-3])\s*학년(?!도).*?(\d+)\s*반")
_YEAR_SEM_RE = re.compile(r"(\d{4})\s*학년도\s*(\d)\s*학기")
_FOOTER_RE = re.compile(r"^\s*\d+\s*/\s*\d+\s+")
_SUBJECT_RE = re.compile(r"^(.*?)\s*\(\s*(\d+)\s*\)\s*$")
_RAW_SCORE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)(?:\s*\([^)]*\))?\s*$")

_ATT_COUNT_FIELDS = (
    "school_days",
    "absence_illness",
    "absence_unexcused",
    "absence_other",
    "tardy_illness",
    "tardy_unexcused",
    "tardy_other",
    "early_leave_illness",
    "early_leave_unexcused",
    "early_leave_other",
    "result_illness",
    "result_unexcused",
    "result_other",
)


def _norm_label(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", "", str(value)).strip()


def _validate_and_open_workbook(data: bytes):
    if len(data) > MAX_NEIS_EXCEL_BYTES:
        raise AppException(ErrorCode.FILE_TOO_LARGE)
    if not data.startswith(b"PK\x03\x04"):
        raise AppException(ErrorCode.INVALID_FILE_TYPE)
    try:
        validate_xlsx_workbook_limits(
            BytesIO(data),
            max_sheets=5,
            max_rows=5000,
            max_cols=100,
            max_total_cells=100_000,
        )
        workbook = load_workbook(BytesIO(data), read_only=True, data_only=False, keep_links=True)
    except AppException:
        raise
    except (BadZipFile, KeyError, ValueError, OSError) as exc:
        raise AppException(ErrorCode.INVALID_FILE_TYPE) from exc

    if getattr(workbook, "_external_links", []):
        workbook.close()
        raise AppException(ErrorCode.INVALID_FILE_TYPE, "외부 링크가 포함된 파일은 허용하지 않습니다.")
    return workbook


def _read_safe_rows(ws) -> list[tuple[int, list[Any]]]:
    ws.reset_dimensions()
    rows: list[tuple[int, list[Any]]] = []
    for row_idx, cells in enumerate(ws.iter_rows(), start=1):
        values: list[Any] = []
        for cell in cells:
            if cell.data_type == "f" or contains_excel_formula(cell.value):
                raise AppException(ErrorCode.INVALID_FILE_TYPE, "수식은 허용하지 않습니다.")
            if cell.data_type == "e":
                raise AppException(ErrorCode.INVALID_FILE_TYPE, "오류 셀이 포함된 파일은 허용하지 않습니다.")
            values.append(cell.value)
        rows.append((row_idx, values))
    return rows


def _parse_int(value: Any, *, default: int | None = None, allow_negative: bool = False) -> int | None:
    if value is None:
        return default
    if isinstance(value, bool):
        raise AppException(ErrorCode.VALIDATION_ERROR, "올바르지 않은 숫자 형식입니다.")
    if isinstance(value, int):
        result = value
    elif isinstance(value, float):
        if not value.is_integer():
            raise AppException(ErrorCode.VALIDATION_ERROR, "정수가 아닌 값이 포함되어 있습니다.")
        result = int(value)
    else:
        text = str(value).strip()
        if not text:
            return default
        if not re.fullmatch(r"\d+", text):
            return default if allow_negative is False and default is not None and not text.isdigit() else None
        result = int(text)
    if not allow_negative and result < 0:
        raise AppException(ErrorCode.VALIDATION_ERROR, "음수 값은 허용되지 않습니다.")
    return result


def _parse_strict_count(value: Any) -> int:
    if value is None or (isinstance(value, str) and not value.strip()):
        return 0
    if isinstance(value, bool):
        raise AppException(ErrorCode.VALIDATION_ERROR, "출결 일수는 정수여야 합니다.")
    if isinstance(value, int):
        num = value
    elif isinstance(value, float) and value.is_integer():
        num = int(value)
    elif isinstance(value, str) and re.fullmatch(r"\d+", value.strip()):
        num = int(value.strip())
    else:
        raise AppException(ErrorCode.VALIDATION_ERROR, f"출결 수치를 해석할 수 없습니다: {value}")
    if num < 0:
        raise AppException(ErrorCode.VALIDATION_ERROR, "출결 수치는 음수일 수 없습니다.")
    return num


def _is_footer_row(row_text: str) -> bool:
    stripped = row_text.strip()
    if not stripped:
        return True
    if _FOOTER_RE.match(stripped):
        return True
    return "고등학교" in stripped or "중학교" in stripped or stripped.startswith("※")


def parse_neis_attendance(data: bytes) -> dict[str, Any]:
    """NEIS 학교생활기록부 출결상황 XLSX를 파싱합니다."""
    workbook = _validate_and_open_workbook(data)
    try:
        rows = _read_safe_rows(workbook.active)
    finally:
        workbook.close()

    detected_grade: int | None = None
    detected_class: int | None = None
    for _, values in rows[:10]:
        joined = " ".join(str(v).strip() for v in values if v is not None and str(v).strip())
        match = _CLASS_RE.search(joined)
        if match:
            detected_grade = int(match.group(1))
            detected_class = int(match.group(2))
            break

    if detected_grade is None or detected_class is None:
        raise AppException(ErrorCode.VALIDATION_ERROR, "학년·반 헤더(예: 1학년 3반)를 찾을 수 없습니다.")

    students: list[dict[str, Any]] = []
    seen_numbers: set[int] = set()
    col_map: dict[str, int] | None = None
    i = 0
    while i < len(rows):
        row_num, values = rows[i]
        joined = " ".join(str(v).strip() for v in values if v is not None and str(v).strip())
        if not joined or _is_footer_row(joined):
            i += 1
            continue

        labels = [_norm_label(v) for v in values]
        if ("번호" in labels and "성명" in labels) or ("수업일수" in labels and "번호" in labels):
            # Build column map dynamically from the 2-row header if possible
            inferred: dict[str, int] = {}
            for idx, lbl in enumerate(labels):
                if lbl == "번호":
                    inferred["number"] = idx
                elif lbl == "성명":
                    inferred["name"] = idx
                elif lbl == "학년":
                    inferred["grade"] = idx
                elif lbl == "수업일수":
                    inferred["school_days"] = idx
                elif lbl == "특기사항":
                    inferred["remarks"] = idx
            if i + 1 < len(rows):
                sub_labels = [_norm_label(v) for v in rows[i + 1][1]]
                sub_cols = [idx for idx, lbl in enumerate(sub_labels) if lbl in ("질병", "미인정", "기타")]
                if len(sub_cols) == 12:
                    for field_name, col_idx in zip(_ATT_COUNT_FIELDS[1:], sub_cols):
                        inferred[field_name] = col_idx
                    i += 2
                    col_map = inferred
                    continue
            col_map = inferred
            i += 1
            continue

        if any(tok in labels for tok in ("결석", "지각", "조퇴", "결과", "질병", "미인정", "기타")):
            i += 1
            continue

        if col_map and "number" in col_map and "name" in col_map:
            num_idx = col_map["number"]
            name_idx = col_map["name"]
            raw_num = values[num_idx] if num_idx < len(values) else None
            raw_name = values[name_idx] if name_idx < len(values) else None
        else:
            raw_num = values[0] if len(values) > 0 else None
            raw_name = values[1] if len(values) > 1 else None

        student_no = _parse_int(raw_num)
        student_name = str(raw_name).strip() if raw_name is not None else ""
        if student_no is None or student_no <= 0 or not student_name:
            i += 1
            continue

        if student_no in seen_numbers:
            raise AppException(ErrorCode.VALIDATION_ERROR, f"중복된 학생 번호가 있습니다: {student_no}")

        if col_map and all(k in col_map for k in _ATT_COUNT_FIELDS):
            grade_idx = col_map.get("grade")
            row_grade = _parse_int(
                values[grade_idx] if grade_idx is not None and grade_idx < len(values) else None,
                default=detected_grade,
            )
            counts = {
                field: _parse_strict_count(values[col_map[field]] if col_map[field] < len(values) else None)
                for field in _ATT_COUNT_FIELDS
            }
            remarks_idx = col_map.get("remarks")
            remarks_val = (
                values[remarks_idx] if remarks_idx is not None and remarks_idx < len(values) else None
            )
        else:
            non_empty_indices = [idx for idx, v in enumerate(values) if v is not None]
            if len(values) < 16 or max(non_empty_indices, default=-1) < 15:
                raise AppException(ErrorCode.VALIDATION_ERROR, f"{row_num}행 출결 열 개수가 부족합니다.")
            row_grade = _parse_int(values[2], default=detected_grade)
            counts = {
                field: _parse_strict_count(values[3 + offset])
                for offset, field in enumerate(_ATT_COUNT_FIELDS)
            }
            remarks_val = values[16] if len(values) > 16 else None

        remarks = str(remarks_val).strip()[:500] if remarks_val is not None and str(remarks_val).strip() else None
        seen_numbers.add(student_no)
        students.append(
            {
                "row_number": row_num,
                "grade": row_grade if row_grade is not None else detected_grade,
                "class_no": detected_class,
                "number": student_no,
                "name": student_name,
                **counts,
                "remarks": remarks,
            }
        )
        i += 1

    if not students:
        raise AppException(ErrorCode.VALIDATION_ERROR, "파싱된 학생 출결 데이터가 없습니다.")

    return {
        "grade": detected_grade,
        "class_no": detected_class,
        "students": students,
    }


def _parse_raw_score(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    match = _RAW_SCORE_RE.match(text)
    if not match:
        return None
    return float(match.group(1))


def _parse_achievement(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip().upper()
    if text in ("A", "B", "C", "D", "E"):
        return text
    return None


def _parse_rank_grade(value: Any) -> int | None:
    num = _parse_int(value)
    if num is not None and 1 <= num <= 9:
        return num
    return None


def parse_neis_grades(data: bytes) -> dict[str, Any]:
    """NEIS 학기말 성적 종합일람표 XLSX를 파싱합니다."""
    workbook = _validate_and_open_workbook(data)
    try:
        rows = _read_safe_rows(workbook.active)
    finally:
        workbook.close()

    detected_year: int | None = None
    detected_semester: int | None = None
    detected_grade: int | None = None
    detected_class: int | None = None

    for _, values in rows[:10]:
        joined = " ".join(str(v).strip() for v in values if v is not None and str(v).strip())
        if detected_year is None:
            ys = _YEAR_SEM_RE.search(joined)
            if ys:
                detected_year = int(ys.group(1))
                detected_semester = int(ys.group(2))
        if detected_grade is None:
            gc = _CLASS_RE.search(joined)
            if gc:
                detected_grade = int(gc.group(1))
                detected_class = int(gc.group(2))

    if detected_grade is None or detected_class is None:
        raise AppException(ErrorCode.VALIDATION_ERROR, "학년·반 헤더를 찾을 수 없습니다.")

    header_idx: int | None = None
    num_col = 0
    name_col = 1
    label_col = 2
    subjects: list[dict[str, Any]] = []

    for idx, (_, values) in enumerate(rows[:20]):
        labels = [_norm_label(v) for v in values]
        if "번호" in labels and "성명" in labels and any(k in labels for k in ("교과목", "과목")):
            header_idx = idx
            num_col = labels.index("번호")
            name_col = labels.index("성명")
            label_col = labels.index("교과목") if "교과목" in labels else labels.index("과목")
            for col in range(label_col + 1, len(values)):
                raw_subj = values[col]
                if raw_subj is None:
                    continue
                subj_text = str(raw_subj).strip()
                if not subj_text:
                    continue
                match = _SUBJECT_RE.match(subj_text)
                if match:
                    subj_name = match.group(1).strip()
                    credits = int(match.group(2))
                else:
                    subj_name = subj_text
                    credits = 1
                subjects.append(
                    {
                        "col": col,
                        "name": subj_name,
                        "credits": max(credits, 1),
                        "has_rank_grade": False,
                    }
                )
            break

    if header_idx is None or not subjects:
        raise AppException(ErrorCode.VALIDATION_ERROR, "성적표 교과목 헤더 행을 찾을 수 없습니다.")

    students: list[dict[str, Any]] = []
    seen_numbers: set[int] = set()
    i = header_idx + 1
    while i < len(rows):
        row_num, values = rows[i]
        joined = " ".join(str(v).strip() for v in values if v is not None and str(v).strip())
        if not joined or _is_footer_row(joined):
            i += 1
            continue

        row_label = _norm_label(values[label_col] if label_col < len(values) else None)
        if any(skip in joined for skip in ("과목평균", "성취도별분포", "성취도별 분포")):
            i += 1
            continue

        raw_no = values[num_col] if num_col < len(values) else None
        raw_name = values[name_col] if name_col < len(values) else None
        student_no = _parse_int(raw_no)
        student_name = str(raw_name).strip() if raw_name is not None else ""

        if student_no is None or student_no <= 0 or not student_name:
            i += 1
            continue

        if student_no in seen_numbers:
            raise AppException(ErrorCode.VALIDATION_ERROR, f"중복된 학생 번호가 있습니다: {student_no}")

        # Expect up to 5-row block per student (합계(원점수), 성취도, 석차등급, 석차, 수강자수)
        block_scores: dict[str, dict[str, Any]] = {
            s["name"]: {
                "name": s["name"],
                "raw_score": None,
                "achievement": None,
                "rank_grade": None,
                "rank": None,
                "enrolled_count": None,
            }
            for s in subjects
        }

        consumed = 0
        for offset in range(5):
            if i + offset >= len(rows):
                break
            _, b_vals = rows[i + offset]
            b_joined = " ".join(str(v).strip() for v in b_vals if v is not None and str(v).strip())
            if offset > 0 and (not b_joined or _is_footer_row(b_joined)):
                break
            if offset > 0:
                next_no = _parse_int(b_vals[num_col] if num_col < len(b_vals) else None)
                next_name = str(b_vals[name_col]).strip() if name_col < len(b_vals) and b_vals[name_col] else ""
                if next_no is not None and next_no > 0 and next_name:
                    break
            b_label = _norm_label(b_vals[label_col] if label_col < len(b_vals) else None)
            if "합계" in b_label or "원점수" in b_label or (offset == 0 and "성취도" not in row_label):
                for s in subjects:
                    val = b_vals[s["col"]] if s["col"] < len(b_vals) else None
                    block_scores[s["name"]]["raw_score"] = _parse_raw_score(val)
            elif "성취도" in b_label:
                for s in subjects:
                    val = b_vals[s["col"]] if s["col"] < len(b_vals) else None
                    block_scores[s["name"]]["achievement"] = _parse_achievement(val)
            elif "석차등급" in b_label:
                for s in subjects:
                    val = b_vals[s["col"]] if s["col"] < len(b_vals) else None
                    rg = _parse_rank_grade(val)
                    block_scores[s["name"]]["rank_grade"] = rg
                    if rg is not None:
                        s["has_rank_grade"] = True
            elif "수강자수" in b_label:
                for s in subjects:
                    val = b_vals[s["col"]] if s["col"] < len(b_vals) else None
                    block_scores[s["name"]]["enrolled_count"] = _parse_int(val)
            elif "석차" in b_label:
                for s in subjects:
                    val = b_vals[s["col"]] if s["col"] < len(b_vals) else None
                    block_scores[s["name"]]["rank"] = _parse_int(val)
            consumed += 1

        score_list = list(block_scores.values())
        has_scores = any(
            sc["raw_score"] is not None or sc["achievement"] is not None or sc["rank_grade"] is not None
            for sc in score_list
        )
        seen_numbers.add(student_no)
        students.append(
            {
                "row_number": row_num,
                "grade": detected_grade,
                "class_no": detected_class,
                "number": student_no,
                "name": student_name,
                "has_scores": has_scores,
                "scores": score_list,
            }
        )
        i += max(consumed, 1)

    if not students:
        raise AppException(ErrorCode.VALIDATION_ERROR, "파싱된 학생 성적 데이터가 없습니다.")

    return {
        "detected_year": detected_year,
        "detected_semester": detected_semester,
        "grade": detected_grade,
        "class_no": detected_class,
        "subjects": [
            {"name": s["name"], "credits": s["credits"], "has_rank_grade": s["has_rank_grade"]}
            for s in subjects
        ],
        "students": students,
    }
