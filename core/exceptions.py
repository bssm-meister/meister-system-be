"""
core/exceptions.py - Part A~D 공식 33종 ErrorCode 및 표준 예외 계층.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Dict, Optional, Union

from fastapi.responses import JSONResponse

from schemas.common import SrFormat


class ErrorCode(StrEnum):
    """Meister V2 공식 비즈니스/보안 에러 코드 (33종)."""

    # 400 Bad Request
    VALIDATION_ERROR = "VALIDATION_ERROR"
    INVALID_SCORE = "INVALID_SCORE"
    INVALID_POINT_SIGN = "INVALID_POINT_SIGN"
    INVALID_FILE_TYPE = "INVALID_FILE_TYPE"
    FILE_TOO_LARGE = "FILE_TOO_LARGE"
    INACTIVE_YEAR = "INACTIVE_YEAR"
    INVALID_PASSWORD_FORMAT = "INVALID_PASSWORD_FORMAT"
    INVALID_OTP_CODE = "INVALID_OTP_CODE"
    OTP_MAX_ATTEMPTS_EXCEEDED = "OTP_MAX_ATTEMPTS_EXCEEDED"
    EMAIL_COOLDOWN_ACTIVE = "EMAIL_COOLDOWN_ACTIVE"
    VOLUNTEER_DAILY_LIMIT_EXCEEDED = "VOLUNTEER_DAILY_LIMIT_EXCEEDED"
    VOLUNTEER_ASSISTANT_SEMESTER_LIMIT_EXCEEDED = "VOLUNTEER_ASSISTANT_SEMESTER_LIMIT_EXCEEDED"
    TEMPORARY_ITEM_CONSUMED = "TEMPORARY_ITEM_CONSUMED"
    INVALID_PLAN_STATE = "INVALID_PLAN_STATE"

    # 401 Unauthorized
    UNAUTHORIZED = "UNAUTHORIZED"
    INVALID_DOWNLOAD_TICKET = "INVALID_DOWNLOAD_TICKET"
    TOKEN_REVOKED = "TOKEN_REVOKED"

    # 403 Forbidden
    FORBIDDEN = "FORBIDDEN"
    FORBIDDEN_CLASS_ACCESS = "FORBIDDEN_CLASS_ACCESS"
    FORBIDDEN_EVALUATOR = "FORBIDDEN_EVALUATOR"
    MUST_CHANGE_PASSWORD = "MUST_CHANGE_PASSWORD"

    # 404 Not Found
    NOT_FOUND = "NOT_FOUND"
    USER_NOT_FOUND = "USER_NOT_FOUND"
    SUBMISSION_NOT_FOUND = "SUBMISSION_NOT_FOUND"

    # 409 Conflict
    CONFLICT = "CONFLICT"
    DUPLICATE_LOGIN_ID = "DUPLICATE_LOGIN_ID"
    EVALUATION_PERIOD_CLOSED = "EVALUATION_PERIOD_CLOSED"
    OPTIMISTIC_LOCK_CONFLICT = "OPTIMISTIC_LOCK_CONFLICT"

    # 422 Unprocessable Entity
    UNPROCESSABLE_ENTITY = "UNPROCESSABLE_ENTITY"

    # 429 Too Many Requests
    RATE_LIMIT_EXCEEDED = "RATE_LIMIT_EXCEEDED"

    # 503 Service Unavailable
    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"

    # 500 Internal / Generic HTTP Error
    INTERNAL_SERVER_ERROR = "INTERNAL_SERVER_ERROR"
    HTTP_ERROR = "HTTP_ERROR"


ERROR_STATUS_MAP: Dict[ErrorCode, int] = {
    ErrorCode.VALIDATION_ERROR: 400,
    ErrorCode.INVALID_SCORE: 400,
    ErrorCode.INVALID_POINT_SIGN: 400,
    ErrorCode.INVALID_FILE_TYPE: 400,
    ErrorCode.FILE_TOO_LARGE: 400,
    ErrorCode.INACTIVE_YEAR: 400,
    ErrorCode.INVALID_PASSWORD_FORMAT: 400,
    ErrorCode.INVALID_OTP_CODE: 400,
    ErrorCode.OTP_MAX_ATTEMPTS_EXCEEDED: 400,
    ErrorCode.EMAIL_COOLDOWN_ACTIVE: 400,
    ErrorCode.VOLUNTEER_DAILY_LIMIT_EXCEEDED: 400,
    ErrorCode.VOLUNTEER_ASSISTANT_SEMESTER_LIMIT_EXCEEDED: 400,
    ErrorCode.TEMPORARY_ITEM_CONSUMED: 400,
    ErrorCode.INVALID_PLAN_STATE: 400,
    ErrorCode.UNAUTHORIZED: 401,
    ErrorCode.INVALID_DOWNLOAD_TICKET: 401,
    ErrorCode.TOKEN_REVOKED: 401,
    ErrorCode.FORBIDDEN: 403,
    ErrorCode.FORBIDDEN_CLASS_ACCESS: 403,
    ErrorCode.FORBIDDEN_EVALUATOR: 403,
    ErrorCode.MUST_CHANGE_PASSWORD: 403,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.USER_NOT_FOUND: 404,
    ErrorCode.SUBMISSION_NOT_FOUND: 404,
    ErrorCode.CONFLICT: 409,
    ErrorCode.DUPLICATE_LOGIN_ID: 409,
    ErrorCode.EVALUATION_PERIOD_CLOSED: 409,
    ErrorCode.OPTIMISTIC_LOCK_CONFLICT: 409,
    ErrorCode.UNPROCESSABLE_ENTITY: 422,
    ErrorCode.RATE_LIMIT_EXCEEDED: 429,
    ErrorCode.SERVICE_UNAVAILABLE: 503,
    ErrorCode.INTERNAL_SERVER_ERROR: 500,
    ErrorCode.HTTP_ERROR: 500,
}

ERROR_DEFAULT_MESSAGES: Dict[ErrorCode, str] = {
    ErrorCode.VALIDATION_ERROR: "요청 데이터가 올바르지 않습니다.",
    ErrorCode.INVALID_SCORE: "유효한 배점 범위를 벗어났습니다.",
    ErrorCode.INVALID_POINT_SIGN: "상벌점 유형과 점수 부호가 일치하지 않습니다.",
    ErrorCode.INVALID_FILE_TYPE: "허용되지 않은 파일 형식이거나 파일 시그니처가 일치하지 않습니다.",
    ErrorCode.FILE_TOO_LARGE: "파일 용량이 최대 제한(50MB)을 초과했습니다.",
    ErrorCode.INACTIVE_YEAR: "비활성 또는 마감된 학년도에는 등록 및 수정을 할 수 없습니다.",
    ErrorCode.INVALID_PASSWORD_FORMAT: "비밀번호 복잡도 기준을 충족하지 않습니다.",
    ErrorCode.INVALID_OTP_CODE: "이메일 인증번호가 일치하지 않거나 만료되었습니다.",
    ErrorCode.OTP_MAX_ATTEMPTS_EXCEEDED: "OTP 인증 시도 횟수(5회)를 초과하여 인증번호가 무효화되었습니다.",
    ErrorCode.EMAIL_COOLDOWN_ACTIVE: "인증번호 재발송 대기시간(60초)이 경과하지 않았습니다.",
    ErrorCode.VOLUNTEER_DAILY_LIMIT_EXCEEDED: "일일 봉사시간 인정 상한을 초과했습니다.",
    ErrorCode.VOLUNTEER_ASSISTANT_SEMESTER_LIMIT_EXCEEDED: "교내 도우미 봉사활동 학기당 상한(20시간)을 초과했습니다.",
    ErrorCode.TEMPORARY_ITEM_CONSUMED: "이미 사용 완료된 일회용 임시 평가 항목입니다.",
    ErrorCode.INVALID_PLAN_STATE: "승인된 사전 계획서 상태가 아닙니다.",
    ErrorCode.UNAUTHORIZED: "인증이 필요하거나 유효하지 않은 토큰입니다.",
    ErrorCode.INVALID_DOWNLOAD_TICKET: "다운로드 티켓이 유효하지 않거나 만료되었습니다.",
    ErrorCode.TOKEN_REVOKED: "보안 조치로 세션이 무효화되었습니다. 다시 로그인해주세요.",
    ErrorCode.FORBIDDEN: "해당 작업에 대한 접근 권한이 없습니다.",
    ErrorCode.FORBIDDEN_CLASS_ACCESS: "담당 학급 학생의 데이터에만 접근할 수 있습니다.",
    ErrorCode.FORBIDDEN_EVALUATOR: "해당 제출 건에 대한 심사 권한이 없습니다.",
    ErrorCode.MUST_CHANGE_PASSWORD: "최초 로그인 또는 비밀번호 초기화 계정입니다. 비밀번호 변경이 필요합니다.",
    ErrorCode.NOT_FOUND: "요청한 리소스를 찾을 수 없습니다.",
    ErrorCode.USER_NOT_FOUND: "사용자를 찾을 수 없습니다.",
    ErrorCode.SUBMISSION_NOT_FOUND: "해당 증빙 제출물을 찾을 수 없습니다.",
    ErrorCode.CONFLICT: "요청이 현재 리소스 상태와 충돌합니다.",
    ErrorCode.DUPLICATE_LOGIN_ID: "이미 사용 중인 로그인 아이디 또는 이메일입니다.",
    ErrorCode.EVALUATION_PERIOD_CLOSED: "이미 마감된 평가 차수입니다.",
    ErrorCode.OPTIMISTIC_LOCK_CONFLICT: "다른 사용자에 의해 데이터가 이미 변경되었습니다. 새로고침 후 다시 시도해주세요.",
    ErrorCode.UNPROCESSABLE_ENTITY: "요청을 처리할 수 없는 의미론적 규칙 위반입니다.",
    ErrorCode.RATE_LIMIT_EXCEEDED: "요청 빈도 제한을 초과했습니다. 잠시 후 다시 시도해주세요.",
    ErrorCode.SERVICE_UNAVAILABLE: "일시적인 서비스 장애가 발생했습니다. 잠시 후 다시 시도해주세요.",
    ErrorCode.INTERNAL_SERVER_ERROR: "서버 내부 오류가 발생했습니다.",
    ErrorCode.HTTP_ERROR: "HTTP 요청 처리 중 오류가 발생했습니다.",
}


class AppException(Exception):
    """V2 전역 표준 애플리케이션 예외."""

    def __init__(
        self,
        error_code: Union[ErrorCode, str],
        message: Optional[str] = None,
        status_code: Optional[int] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        if isinstance(error_code, ErrorCode):
            resolved_code = error_code
        else:
            try:
                resolved_code = ErrorCode(str(error_code))
            except ValueError:
                resolved_code = ErrorCode.HTTP_ERROR

        self.error_code: ErrorCode = resolved_code
        self.status_code: int = (
            status_code if status_code is not None else ERROR_STATUS_MAP.get(resolved_code, 500)
        )
        self.message: str = (
            message if message is not None else ERROR_DEFAULT_MESSAGES.get(resolved_code, "요청 처리 중 오류가 발생했습니다.")
        )
        self.details: Optional[Dict[str, Any]] = details
        super().__init__(self.message)


class RedisUnavailableError(AppException):
    """Redis 장애 또는 서킷 브레이커 OPEN 시 Fail-Closed(503) 차단 예외."""

    def __init__(
        self,
        message: str = ERROR_DEFAULT_MESSAGES[ErrorCode.SERVICE_UNAVAILABLE],
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(
            error_code=ErrorCode.SERVICE_UNAVAILABLE,
            message=message,
            status_code=503,
            details=details,
        )


def error_json_response(
    status_code: int,
    code: Union[ErrorCode, str],
    message: str,
    data: Any = None,
    metadata: Any = None,
) -> JSONResponse:
    """표준 SrFormat 실패 JSONResponse를 생성합니다."""
    payload = SrFormat.fail(
        code=code,
        message=message,
        status_code=status_code,
        data=data,
        metadata=metadata,
    ).model_dump()
    return JSONResponse(status_code=status_code, content=payload)
