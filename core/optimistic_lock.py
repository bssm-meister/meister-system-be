"""
core/optimistic_lock.py - 낙관적 락(Optimistic Lock) 버전 충돌 검증 모듈.

`sast_domain_check.py`의 `BSSM-SQLI-003` (`--strict-sql` 포함) 0건 통과를 위해
동적 테이블명/컬럼명 보간 없이 정적 SQL 리터럴 매핑만 사용합니다.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from core.exceptions import AppException, ErrorCode

try:
    from asyncmy.cursors import DictCursor
except (ImportError, ModuleNotFoundError):  # pragma: no cover
    DictCursor = None  # type: ignore

_LOCK_CHECK_QUERIES: Dict[Tuple[str, str], Tuple[str, ErrorCode]] = {
    ("submissions", "submission_id"): (
        "SELECT version, COALESCE(is_deleted, FALSE) AS is_deleted FROM submissions WHERE submission_id = %s LIMIT 1",
        ErrorCode.SUBMISSION_NOT_FOUND,
    ),
    ("volunteer_plans", "plan_id"): (
        "SELECT version, is_deleted FROM volunteer_plans WHERE plan_id = %s LIMIT 1",
        ErrorCode.NOT_FOUND,
    ),
    ("volunteer_records", "volunteer_id"): (
        "SELECT version, is_deleted FROM volunteer_records WHERE volunteer_id = %s LIMIT 1",
        ErrorCode.NOT_FOUND,
    ),
}


async def assert_optimistic_lock(
    conn: Any,
    table: str,
    pk_col: str,
    pk_val: int,
    expected_version: int,
    rowcount: int,
    not_found_code: Optional[ErrorCode] = None,
) -> None:
    """
    `UPDATE ... SET version = version + 1 WHERE <pk> = %s AND version = %s AND is_deleted = FALSE`
    실행 결과(`rowcount`)가 0일 때 미존재/삭제(404)와 버전 불일치(409 OPTIMISTIC_LOCK_CONFLICT)를 정확히 구분합니다.
    """
    if rowcount > 0:
        return

    entry = _LOCK_CHECK_QUERIES.get((table, pk_col))
    if entry is None:
        raise AppException(
            ErrorCode.VALIDATION_ERROR,
            f"낙관적 락 대상이 올바르지 않습니다: {table}.{pk_col}",
        )

    check_sql, default_not_found = entry
    cursor_kwargs = {"cursor": DictCursor} if DictCursor is not None else {}
    async with conn.cursor(**cursor_kwargs) as cur:
        await cur.execute(check_sql, (pk_val,))
        row = await cur.fetchone()

    if row is None:
        raise AppException(not_found_code or default_not_found)

    is_deleted = row["is_deleted"] if isinstance(row, dict) else row[1]
    if bool(is_deleted):
        raise AppException(not_found_code or default_not_found)

    current_version = row["version"] if isinstance(row, dict) else row[0]
    if int(current_version) != int(expected_version):
        raise AppException(ErrorCode.OPTIMISTIC_LOCK_CONFLICT)

    raise AppException(ErrorCode.OPTIMISTIC_LOCK_CONFLICT)
