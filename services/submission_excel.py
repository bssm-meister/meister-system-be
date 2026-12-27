from io import BytesIO
from pathlib import Path

from openpyxl import load_workbook
from pydantic import ValidationError

from core.exceptions import AppException, ErrorCode
from core.security_utils import validate_xlsx_workbook_limits
from schemas.teacher_direct_grant import DirectGrant


def parse_submission_excel(path: Path | BytesIO, item_id: int):
    validate_xlsx_workbook_limits(path, max_sheets=1, max_rows=501, max_cols=2, max_total_cells=1002)
    workbook = load_workbook(path, read_only=True, data_only=False, keep_links=True)
    try:
        if getattr(workbook, "_external_links", []):
            raise AppException(ErrorCode.INVALID_FILE_TYPE)
        workbook.active.reset_dimensions()
        rows = workbook.active.iter_rows(min_col=1, max_col=2)
        header = next(rows, ())
        if tuple(cell.value for cell in header) != ("student_id", "score"):
            raise AppException(ErrorCode.VALIDATION_ERROR, "student_id와 score 열이 필요합니다.")
        valid, errors = [], []
        seen_students = set()
        for row_number, cells in enumerate(rows, 2):
            if row_number > 501:
                raise AppException(ErrorCode.FILE_TOO_LARGE)
            if any(cell.data_type == "f" for cell in cells):
                raise AppException(ErrorCode.INVALID_FILE_TYPE, "수식은 허용하지 않습니다.")
            student_id, score = (cell.value for cell in cells)
            if student_id is None and score is None:
                continue
            if isinstance(student_id, str) and student_id.strip().isascii() and student_id.strip().isdigit():
                student_id = int(student_id.strip())
            elif isinstance(student_id, float) and student_id.is_integer():
                student_id = int(student_id)
            try:
                row = DirectGrant(student_id=student_id, item_id=item_id, score=score)
            except ValidationError:
                errors.append({"row": row_number, "reason": "INVALID_ROW"})
            else:
                if row.student_id in seen_students:
                    errors.append({"row": row_number, "student_id": row.student_id, "reason": "DUPLICATE_STUDENT"})
                else:
                    seen_students.add(row.student_id)
                    valid.append((row_number, row))
        if not valid and not errors:
            raise AppException(ErrorCode.VALIDATION_ERROR, "등록할 실적이 없습니다.")
        return valid, errors
    finally:
        workbook.close()
