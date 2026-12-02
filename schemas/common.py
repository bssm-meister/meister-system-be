"""V2 표준 API 응답 봉투(SrFormat) 및 페이징 메타데이터 스키마."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Generic, Optional, TypeVar, Union

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")

KST = timezone(timedelta(hours=9))


def now_kst_iso() -> str:
    """현재 시각을 KST(+09:00) ISO-8601 문자열로 반환합니다."""
    return datetime.now(KST).isoformat(timespec="seconds")


class StrictBaseModel(BaseModel):
    """미정의 필드 주입(Mass Assignment)을 차단하는 요청 DTO 기본 클래스."""

    model_config = ConfigDict(extra="forbid")


class ErrorDetail(BaseModel):
    """표준 에러 상세 정보 (레거시 3필드 호환 `error` 필드)."""

    code: str = Field(..., description="비즈니스 에러 코드")
    message: str = Field(..., description="사용자 안내 에러 메시지")


class PageMetadata(BaseModel):
    """목록 조회 API 표준 페이징 메타데이터."""

    page: int = Field(..., ge=1, description="현재 페이지 번호 (1부터 시작)")
    size: int = Field(..., ge=1, description="페이지당 항목 수")
    total_elements: int = Field(..., ge=0, description="전체 항목 수")
    total_pages: int = Field(..., ge=0, description="전체 페이지 수")
    has_next: bool = Field(..., description="다음 페이지 존재 여부")
    has_prev: bool = Field(..., description="이전 페이지 존재 여부")
    server_time: str = Field(default_factory=now_kst_iso, description="서버 현재 시각 (KST ISO-8601)")


class SrFormat(BaseModel, Generic[T]):
    """
    Meister V2 표준 응답 봉투.
    표준 5필드(status, code, message, data, metadata)와
    레거시 3필드(status_code, success, error)를 동시 직렬화합니다.
    """

    # 표준 5필드
    status: int = Field(default=200, description="HTTP 상태 코드")
    code: str = Field(default="SUCCESS", description="비즈니스 결과/에러 코드")
    message: str = Field(default="요청이 성공적으로 처리되었습니다.", description="응답 메시지")
    data: Optional[T] = Field(default=None, description="응답 데이터 페이로드")
    metadata: Optional[Union[PageMetadata, Dict[str, Any]]] = Field(
        default=None, description="페이징 또는 부가 메타데이터"
    )

    # 레거시 3필드 동시 직렬화
    status_code: int = Field(default=200, description="HTTP 상태 코드 (레거시 호환)")
    success: bool = Field(default=True, description="성공 여부")
    error: Optional[ErrorDetail] = Field(default=None, description="실패 시 에러 객체")

    @classmethod
    def ok(
        cls,
        data: Optional[T] = None,
        message: str = "요청이 성공적으로 처리되었습니다.",
        status_code: int = 200,
        metadata: Optional[Union[PageMetadata, Dict[str, Any]]] = None,
        code: str = "SUCCESS",
    ) -> "SrFormat[T]":
        """표준 성공 응답 봉투를 생성합니다."""
        return cls(
            status=status_code,
            code=code,
            message=message,
            data=data,
            metadata=metadata,
            status_code=status_code,
            success=True,
            error=None,
        )

    @classmethod
    def fail(
        cls,
        code: Any,
        message: str,
        status_code: int = 400,
        data: Optional[Any] = None,
        metadata: Optional[Union[PageMetadata, Dict[str, Any]]] = None,
    ) -> "SrFormat[None]":
        """표준 실패 응답 봉투를 생성합니다."""
        code_str = str(code.value) if hasattr(code, "value") else str(code)
        return cls(
            status=status_code,
            code=code_str,
            message=message,
            data=data,
            metadata=metadata,
            status_code=status_code,
            success=False,
            error=ErrorDetail(code=code_str, message=message),
        )
