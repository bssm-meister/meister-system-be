"""
core/pagination.py - 표준 페이지네이션 및 화이트리스트 기반 ORDER BY 정렬 검증 모듈.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, Field

from core.exceptions import AppException, ErrorCode
from schemas.common import PageMetadata, now_kst_iso


class PaginationParams(BaseModel):
    """목록 조회 API 공통 페이징/정렬 파라미터."""

    page: int = Field(default=1, ge=1, le=10000, description="페이지 번호 (1~10000)")
    size: int = Field(default=20, ge=1, le=100, description="페이지 크기 (1~100)")
    sort_by: str | None = Field(default=None, description="정렬 기준 필드명")
    sort_direction: Literal["asc", "desc"] = Field(default="desc", description="정렬 방향")

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.size


def validate_sort_order(
    sort_by: str | None,
    sort_direction: str | None,
    allowed_columns: Mapping[str, str],
    default_column: str,
) -> str:
    """
    허용된 컬럼 화이트리스트 매핑(`allowed_columns`)과 정렬 방향(`asc`/`desc`)만 허용하여
    안전한 SQL `ORDER BY` 절 문자열을 반환합니다.
    미허용 값 전달 시 `400 VALIDATION_ERROR`를 발생시킵니다.
    """
    if default_column not in allowed_columns:
        raise ValueError(f"default_column '{default_column}' must exist in allowed_columns")

    key = sort_by.strip() if isinstance(sort_by, str) and sort_by.strip() else default_column
    if key not in allowed_columns:
        raise AppException(
            ErrorCode.VALIDATION_ERROR,
            f"지원하지 않는 정렬 필드입니다: {key}",
        )

    direction_raw = (sort_direction or "desc").strip().lower()
    if direction_raw not in ("asc", "desc"):
        raise AppException(
            ErrorCode.VALIDATION_ERROR,
            f"정렬 방향은 asc 또는 desc만 허용됩니다: {sort_direction}",
        )

    sql_column = allowed_columns[key]
    sql_direction = "ASC" if direction_raw == "asc" else "DESC"
    return f"{sql_column} {sql_direction}"


def build_page_metadata(page: int, size: int, total_elements: int) -> PageMetadata:
    """총 건수와 page/size로부터 표준 PageMetadata를 생성합니다."""
    safe_total = max(0, int(total_elements))
    total_pages = 0 if safe_total == 0 else (safe_total + size - 1) // size
    return PageMetadata(
        page=page,
        size=size,
        total_elements=safe_total,
        total_pages=total_pages,
        has_next=page < total_pages,
        has_prev=page > 1,
        server_time=now_kst_iso(),
    )
