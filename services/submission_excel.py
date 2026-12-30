from io import BytesIO
from pathlib import Path

from openpyxl import load_workbook
from pydantic import ValidationError

from core.exceptions import AppException, ErrorCode
from core.security_utils import validate_xlsx_workbook_limits
from schemas.teacher_direct_grant import DirectGrant


def _parse_int_cell(value):
    if isinstance(value, str) and value.strip().isascii() and value.strip().isdigit():
        return int(value.strip())
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def parse_submission_excel_rows(path: Path | BytesIO, item_id: int):
    """엑셀 실적 일괄 업로드 파서. (student_id, score) 또는 (학번/student_number, 점수/score) 지원."""
    validate_xlsx_workbook_limits(path, max_sheets=1, max_rows=501, max_cols=2, max_total_cells=1002)
    workbook = load_workbook(path, read_only=True, data_only=False, keep_links=True)
    try:
        if getattr(workbook, "_external_links", []):
            raise AppException(ErrorCode.INVALID_FILE_TYPE)
        workbook.active.reset_dimensions()
        rows = workbook.active.iter_rows(min_col=1, max_col=2)
        header = next(rows, ())
        header_vals = tuple(str(cell.value).strip() if cell.value is not None else "" for cell in header)
        if header_vals == ("student_id", "score"):
            mode = "student_id"
        elif header_vals in (("student_number", "score"), ("학번", "score"), ("학번", "점수")):
            mode = "student_number"
        else:
            raise AppException(ErrorCode.VALIDATION_ERROR, "학번(또는 student_id)과 점수(score) 열이 필요합니다.")
        valid, errors = [], []
        seen_keys = set()
        for row_number, cells in enumerate(rows, 2):
            if row_number > 501:
                raise AppException(ErrorCode.FILE_TOO_LARGE)
            if any(cell.data_type == "f" for cell in cells):
                raise AppException(ErrorCode.INVALID_FILE_TYPE, "수식은 허용하지 않습니다.")
            raw_key, score = (cell.value for cell in cells)
            if raw_key is None and score is None:
                continue
            key_val = _parse_int_cell(raw_key)
            if mode == "student_id":
                try:
                    row = DirectGrant(student_id=key_val, item_id=item_id, score=score)
                except ValidationError:
                    errors.append({"row": row_number, "reason": "INVALID_ROW"})
                else:
                    if row.student_id in seen_keys:
                        errors.append({"row": row_number, "student_id": row.student_id, "reason": "DUPLICATE_STUDENT"})
                    else:
                        seen_keys.add(row.student_id)
                        valid.append((row_number, row))
            else:
                if key_val is None or key_val < 1101 or key_val > 3999:
                    errors.append({"row": row_number, "reason": "INVALID_ROW"})
                elif key_val in seen_keys:
                    errors.append({"row": row_number, "reason": "DUPLICATE_STUDENT"})
                else:
                    seen_keys.add(key_val)
                    valid.append((row_number, (key_val, score)))
        if not valid and not errors:
            raise AppException(ErrorCode.VALIDATION_ERROR, "등록할 실적이 없습니다.")
        return mode, valid, errors
    finally:
        workbook.close()


def parse_submission_excel(path: Path | BytesIO, item_id: int):
    mode, valid, errors = parse_submission_excel_rows(path, item_id)
    if mode != "student_id":
        raise AppException(ErrorCode.VALIDATION_ERROR, "student_id와 score 열이 필요합니다.")
    return valid, errors
