"""Part A(Platform & Auth) 요청/응답 DTO 스키마."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

from schemas.common import StrictBaseModel


class LoginRequest(StrictBaseModel):
    """[AUTH-01] 사용자 로그인 요청."""

    username: str = Field(..., min_length=1, max_length=320, description="로그인 계정 ID 또는 이메일")
    password: str = Field(..., min_length=1, max_length=128, description="비밀번호")


class RefreshRequest(StrictBaseModel):
    """[AUTH-02] Refresh Token Rotation(RTR) 요청."""

    refresh_token: str = Field(..., min_length=1, description="리프레시 토큰")


class LogoutRequest(StrictBaseModel):
    """[AUTH-03] 선택적 리프레시 토큰 포함 로그아웃 요청."""

    refresh_token: Optional[str] = Field(default=None, description="함께 폐기할 리프레시 토큰 (선택)")


class SendOtpRequest(StrictBaseModel):
    """[AUTH-05] 이메일 OTP 발송 요청."""

    email: str = Field(..., min_length=5, max_length=320, description="수신 이메일 주소")
    purpose: Literal["forgot_password", "email_change", "register"] = Field(
        ..., description="OTP 발급 목적"
    )


class VerifyOtpRequest(StrictBaseModel):
    """[AUTH-06] 이메일 OTP 인증번호 검증 요청."""

    email: str = Field(..., min_length=5, max_length=320, description="이메일 주소")
    code: str = Field(..., min_length=6, max_length=6, pattern=r"^[0-9]{6}$", description="6자리 숫자 인증번호")
    purpose: Literal["forgot_password", "email_change", "register"] = Field(
        ..., description="OTP 검증 목적"
    )


class ForgotPasswordRequest(StrictBaseModel):
    """[AUTH-07] 비밀번호 찾기 재설정 요청."""

    email: str = Field(..., min_length=5, max_length=320, description="계정 이메일")
    reset_token: str = Field(..., min_length=1, description="OTP 검증으로 발급된 1회성 재설정 토큰")
    new_password: str = Field(..., min_length=8, max_length=72, description="새 비밀번호")


class RegisterRequest(StrictBaseModel):
    """[AUTH-08] 초대 코드 기반 회원가입 요청 (단일 DB 트랜잭션)."""

    invitation_code: str = Field(..., min_length=3, max_length=40, description="초대 코드")
    id: str = Field(..., min_length=3, max_length=50, pattern=r"^[A-Za-z0-9_.-]+$", description="로그인 아이디")
    password: str = Field(..., min_length=8, max_length=72, description="비밀번호")
    name: str = Field(..., min_length=1, max_length=20, description="실명")
    email: str = Field(..., min_length=5, max_length=255, description="이메일 주소")
    register_token: str = Field(..., min_length=1, description="OTP(purpose=register) 검증으로 발급된 1회성 가입 토큰")
    admin_registration_code: Optional[str] = Field(
        default=None, max_length=128, description="관리자(role=2) 초대코드 가입 시 필수 2차 인증 코드"
    )


class ForceChangePasswordRequest(StrictBaseModel):
    """[AUTH-09] 강제 비밀번호 변경 요청."""

    current_password: str = Field(..., min_length=1, max_length=128, description="현재(임시) 비밀번호")
    new_password: str = Field(..., min_length=8, max_length=72, description="새 비밀번호")


class ChangeEmailRequest(StrictBaseModel):
    """[AUTH-10] 내 이메일 주소 변경 요청."""

    new_email: str = Field(..., min_length=5, max_length=255, description="새 이메일 주소")
    password: str = Field(..., min_length=1, max_length=128, description="현재 비밀번호 확인")
    email_change_token: str = Field(..., min_length=1, description="OTP 검증으로 발급된 이메일 변경 토큰")


class ChangePasswordRequest(StrictBaseModel):
    """[AUTH-11] 마이페이지 일반 비밀번호 변경 요청."""

    current_password: str = Field(..., min_length=1, max_length=128, description="현재 비밀번호")
    new_password: str = Field(..., min_length=8, max_length=72, description="새 비밀번호")


class UploadTicketRequest(StrictBaseModel):
    """[STOR-02] 60초 일회용 다운로드 티켓 발급 요청."""

    file_path: str = Field(..., min_length=1, max_length=500, description="다운로드 대상 스토리지 상대 경로")


class StorageGcRequest(StrictBaseModel):
    """[STOR-GC] 스토리지 고아 파일 정리 요청."""

    max_age_seconds: int = Field(default=3600, ge=60, le=31536000, description="미참조 경과 기준(초, 기본 1시간)")
    grace_period_hours: Optional[int] = Field(
        default=None, ge=1, le=8760, description="미참조 경과 기준(시간, 지정 시 max_age_seconds보다 우선)"
    )
    dry_run: bool = Field(default=True, description="시뮬레이션 모드 여부 (기본 True — 안전 기본값)")


class SystemPurgeRequest(StrictBaseModel):
    """[SYS-PURGE] 소프트 삭제 만료 데이터 영구 정리 요청."""

    retention_days: int = Field(default=730, ge=1, le=3650, description="보관 일수 기준 (기본 2년)")
    target: Literal["all", "soft_deleted", "expired_students"] = Field(
        default="all", description="파기 대상 범위 (all | soft_deleted | expired_students)"
    )
    dry_run: bool = Field(default=True, description="시뮬레이션 모드 여부 (기본 True — 안전 기본값)")


class UploadFileResponse(BaseModel):
    """[STOR-01] 파일 업로드 응답 DTO."""

    file_path: str
    original_filename: str
    file_size: int
    content_type: str


class UploadTicketResponse(BaseModel):
    """[STOR-02] 60초 일회용 다운로드 티켓 응답 DTO."""

    ticket: str
    download_url: str
    expires_in: int
