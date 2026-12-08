"""
core/config.py - 중앙 집중식 환경설정 및 프로덕션 시크릿 Fail-Fast 검증 모듈.

`pydantic-settings`가 설치되지 않은 가상환경(`old/BE/.venv` 등)에서도
100% 동일하게 동작하도록 `pydantic.BaseModel` + `python-dotenv` + `os.environ` 기반으로 구현합니다.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import List, Mapping, Optional
from urllib.parse import urlparse

from dotenv import load_dotenv
from pydantic import BaseModel, Field

_BE_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(dotenv_path=_BE_ROOT / ".env", override=False)

_BLOCKED_SECRET_PREFIXES = (
    "change_this",
    "generate_",
    "your_",
    "default_",
    "secret",
)
_DEV_FALLBACK_JWT_SECRET = "dev-only-insecure-jwt-secret-key-change-in-production-0000"
_ALLOWED_JWT_ALGORITHMS = frozenset({"HS256", "HS384", "HS512"})
_LOCAL_CORS_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})
_ALLOWED_PROD_EMAIL_PROVIDERS = frozenset({"smtp", "brevo"})
_ALLOWED_SMTP_TLS_MODES = frozenset({"auto", "starttls", "ssl", "none"})


def _parse_bool(raw: Optional[str], default: bool = False) -> bool:
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(raw: Optional[str], default: int) -> int:
    if raw is None or not raw.strip():
        return default
    return int(raw.strip())


def _parse_float(raw: Optional[str], default: float) -> float:
    if raw is None or not raw.strip():
        return default
    return float(raw.strip())


def _parse_csv(raw: Optional[str], default: List[str]) -> List[str]:
    if raw is None or not raw.strip():
        return list(default)
    return [item.strip() for item in raw.split(",") if item.strip()]


def _has_blocked_prefix(value: str) -> bool:
    lowered = value.strip().lower()
    return lowered.startswith(_BLOCKED_SECRET_PREFIXES)


def _extract_redis_url_password(redis_url: str) -> str:
    try:
        parsed = urlparse(redis_url)
        return parsed.password or ""
    except ValueError:
        return ""


class Settings(BaseModel):
    """Meister V2 백엔드 전역 환경설정 모델."""

    ENVIRONMENT: str = "development"
    PROD: bool = False

    # Network & Proxy
    TRUSTED_PROXIES: List[str] = Field(
        default_factory=lambda: ["127.0.0.1", "::1", "localhost", "testclient"]
    )
    TRUST_CLOUDFLARE_HEADERS: bool = False
    CORS_ORIGINS: List[str] = Field(
        default_factory=lambda: [
            "http://localhost:3000",
            "http://127.0.0.1:3000",
            "http://localhost:5173",
        ]
    )

    # Storage
    UPLOAD_ROOT: str = str(_BE_ROOT / "uploads")
    UPLOAD_DIR: str = str(_BE_ROOT / "uploads")

    # MySQL 8.0
    DATABASE_HOST: str = "localhost"
    DATABASE_PORT: int = 3306
    DATABASE_NAME: str = "swMeister"
    DATABASE_USER: str = "meister_app"
    DATABASE_PASSWORD: str = ""
    DATABASE_CHARSET: str = "utf8mb4"
    DATABASE_POOL_MIN: int = 2
    DATABASE_POOL_MAX: int = 15

    # Redis 7
    REDIS_URL: str = "redis://localhost:6379/0"
    REDIS_PASSWORD: str = ""
    REDIS_POOL_MAX: int = 25
    REDIS_SOCKET_TIMEOUT: float = 3.0
    REDIS_SOCKET_CONNECT_TIMEOUT: float = 2.0

    # JWT & Auth
    JWT_SECRET_KEY: str = _DEV_FALLBACK_JWT_SECRET
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 240
    REFRESH_TOKEN_EXPIRE_DAYS: int = 14
    PURPOSE_TOKEN_EXPIRE_MINUTES: int = 10
    ADMIN_REGISTRATION_CODE: str = ""

    # Email / OTP
    EMAIL_PROVIDER: str = "console"
    SMTP_HOST: str = "smtp.gmail.com"
    SMTP_PORT: int = 587
    SMTP_TLS_MODE: str = "auto"
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM_NAME: str = "부산소프트웨어마이스터고등학교"
    BREVO_API_KEY: str = ""
    BREVO_SENDER_EMAIL: str = ""

    # External & Part D AI
    NEIS_API_KEY: str = ""
    AI_PROVIDER: str = "none"
    OPENAI_API_KEY: str = ""
    GEMINI_API_KEY: str = ""
    AI_MODEL: str = ""
    AI_TIMEOUT_SECONDS: float = 30.0

    @property
    def is_production(self) -> bool:
        return self.ENVIRONMENT.strip().lower() == "production" or self.PROD

    def validate_production_secrets(self) -> None:
        """JWT 알고리즘 화이트리스트 및 프로덕션 환경 필수 설정 Fail-Fast 검증."""
        jwt_alg = (self.JWT_ALGORITHM or "").strip()
        if jwt_alg not in _ALLOWED_JWT_ALGORITHMS:
            raise RuntimeError(
                f"[FATAL] 허용되지 않은 JWT_ALGORITHM 설정입니다: {self.JWT_ALGORITHM!r} "
                f"(허용: {', '.join(sorted(_ALLOWED_JWT_ALGORITHMS))})."
            )

        if not self.is_production:
            return

        jwt_key = (self.JWT_SECRET_KEY or "").strip()
        if not jwt_key or jwt_key == _DEV_FALLBACK_JWT_SECRET or len(jwt_key) < 32 or _has_blocked_prefix(jwt_key):
            raise RuntimeError(
                "[FATAL] 프로덕션 환경에서는 32자 이상의 안전한 JWT_SECRET_KEY가 필수입니다 "
                "(change_this/generate_/your_/default_/secret 접두사 차단)."
            )

        db_pw = (self.DATABASE_PASSWORD or "").strip()
        if not db_pw or _has_blocked_prefix(db_pw):
            raise RuntimeError(
                "[FATAL] 프로덕션 환경에서는 안전한 DATABASE_PASSWORD 설정이 필수입니다."
            )

        redis_pw = (self.REDIS_PASSWORD or "").strip() or _extract_redis_url_password(self.REDIS_URL)
        if not redis_pw or _has_blocked_prefix(redis_pw):
            raise RuntimeError(
                "[FATAL] 프로덕션 환경에서는 안전한 REDIS_PASSWORD 또는 인증 정보가 포함된 REDIS_URL이 필수입니다."
            )

        if not self.CORS_ORIGINS or any(origin.strip() == "*" for origin in self.CORS_ORIGINS):
            raise RuntimeError(
                "[FATAL] 프로덕션 환경에서는 와일드카드('*') 또는 빈 CORS_ORIGINS 설정이 허용되지 않습니다."
            )
        for raw_origin in self.CORS_ORIGINS:
            parsed_origin = urlparse(raw_origin.strip())
            origin_host = (parsed_origin.hostname or "").strip().lower()
            if parsed_origin.scheme.lower() != "https" or not origin_host or origin_host in _LOCAL_CORS_HOSTS or origin_host.endswith(".localhost"):
                raise RuntimeError(
                    f"[FATAL] 프로덕션 환경에서는 HTTPS 외부 도메인만 CORS_ORIGINS에 허용됩니다: {raw_origin!r}"
                )

        admin_reg_code = (self.ADMIN_REGISTRATION_CODE or "").strip()
        if admin_reg_code and (len(admin_reg_code) < 16 or _has_blocked_prefix(admin_reg_code)):
            raise RuntimeError(
                "[FATAL] 프로덕션 환경에서 ADMIN_REGISTRATION_CODE 설정 시 16자 이상의 안전한 코드가 필수입니다."
            )

        email_provider = (self.EMAIL_PROVIDER or "").strip().lower()
        if email_provider not in _ALLOWED_PROD_EMAIL_PROVIDERS:
            raise RuntimeError(
                "[FATAL] 프로덕션 환경에서는 EMAIL_PROVIDER로 'smtp' 또는 'brevo'만 사용할 수 있습니다."
            )

        smtp_tls_mode = (self.SMTP_TLS_MODE or "auto").strip().lower()
        if smtp_tls_mode not in _ALLOWED_SMTP_TLS_MODES:
            raise RuntimeError(
                f"[FATAL] 허용되지 않은 SMTP_TLS_MODE 설정입니다: {self.SMTP_TLS_MODE!r} "
                f"(허용: {', '.join(sorted(_ALLOWED_SMTP_TLS_MODES))})."
            )
        if email_provider == "smtp":
            if smtp_tls_mode == "none" or (smtp_tls_mode == "auto" and self.SMTP_PORT not in (465, 587)):
                raise RuntimeError(
                    "[FATAL] 프로덕션 환경에서는 평문 SMTP 전송이 차단됩니다. "
                    "SMTP_TLS_MODE를 'starttls' 또는 'ssl'로 명시하거나 465/587 포트를 사용하십시오."
                )


def load_settings(env: Optional[Mapping[str, str]] = None, *, validate: bool = True) -> Settings:
    """환경변수 매핑으로부터 Settings 인스턴스를 생성하고 프로덕션 시크릿을 검증합니다."""
    source: Mapping[str, str] = os.environ if env is None else env

    environment = (source.get("ENVIRONMENT") or "development").strip()
    prod_flag = _parse_bool(source.get("PROD"), default=False)
    is_prod = environment.lower() == "production" or prod_flag

    upload_root = (source.get("UPLOAD_ROOT") or source.get("UPLOAD_DIR") or str(_BE_ROOT / "uploads")).strip()
    raw_jwt_secret = (source.get("JWT_SECRET_KEY") or "").strip()
    if not raw_jwt_secret and not is_prod:
        raw_jwt_secret = _DEV_FALLBACK_JWT_SECRET

    cfg = Settings(
        ENVIRONMENT=environment,
        PROD=prod_flag,
        TRUSTED_PROXIES=_parse_csv(
            source.get("TRUSTED_PROXIES"),
            ["127.0.0.1", "::1", "localhost", "testclient"],
        ),
        TRUST_CLOUDFLARE_HEADERS=_parse_bool(source.get("TRUST_CLOUDFLARE_HEADERS"), default=False),
        CORS_ORIGINS=_parse_csv(
            source.get("CORS_ORIGINS"),
            ["http://localhost:3000", "http://127.0.0.1:3000", "http://localhost:5173"],
        ),
        UPLOAD_ROOT=upload_root,
        UPLOAD_DIR=upload_root,
        DATABASE_HOST=(source.get("DATABASE_HOST") or "localhost").strip(),
        DATABASE_PORT=_parse_int(source.get("DATABASE_PORT"), 3306),
        DATABASE_NAME=(source.get("DATABASE_NAME") or "swMeister").strip(),
        DATABASE_USER=(source.get("DATABASE_USER") or "meister_app").strip(),
        DATABASE_PASSWORD=source.get("DATABASE_PASSWORD") or "",
        DATABASE_CHARSET=(source.get("DATABASE_CHARSET") or "utf8mb4").strip(),
        DATABASE_POOL_MIN=_parse_int(source.get("DATABASE_POOL_MIN"), 2),
        DATABASE_POOL_MAX=_parse_int(source.get("DATABASE_POOL_MAX"), 15),
        REDIS_URL=(source.get("REDIS_URL") or "redis://localhost:6379/0").strip(),
        REDIS_PASSWORD=source.get("REDIS_PASSWORD") or "",
        REDIS_POOL_MAX=_parse_int(source.get("REDIS_POOL_MAX"), 25),
        REDIS_SOCKET_TIMEOUT=_parse_float(source.get("REDIS_SOCKET_TIMEOUT"), 3.0),
        REDIS_SOCKET_CONNECT_TIMEOUT=_parse_float(source.get("REDIS_SOCKET_CONNECT_TIMEOUT"), 2.0),
        JWT_SECRET_KEY=raw_jwt_secret,
        JWT_ALGORITHM=(source.get("JWT_ALGORITHM") or "HS256").strip(),
        ACCESS_TOKEN_EXPIRE_MINUTES=_parse_int(source.get("ACCESS_TOKEN_EXPIRE_MINUTES"), 240),
        REFRESH_TOKEN_EXPIRE_DAYS=_parse_int(source.get("REFRESH_TOKEN_EXPIRE_DAYS"), 14),
        PURPOSE_TOKEN_EXPIRE_MINUTES=_parse_int(source.get("PURPOSE_TOKEN_EXPIRE_MINUTES"), 10),
        ADMIN_REGISTRATION_CODE=(source.get("ADMIN_REGISTRATION_CODE") or "").strip(),
        EMAIL_PROVIDER=(source.get("EMAIL_PROVIDER") or "console").strip().lower(),
        SMTP_HOST=(source.get("SMTP_HOST") or "smtp.gmail.com").strip(),
        SMTP_PORT=_parse_int(source.get("SMTP_PORT"), 587),
        SMTP_TLS_MODE=(source.get("SMTP_TLS_MODE") or "auto").strip().lower(),
        SMTP_USER=(source.get("SMTP_USER") or "").strip(),
        SMTP_PASSWORD=source.get("SMTP_PASSWORD") or "",
        SMTP_FROM_NAME=(source.get("SMTP_FROM_NAME") or "부산소프트웨어마이스터고등학교").strip(),
        BREVO_API_KEY=(source.get("BREVO_API_KEY") or "").strip(),
        BREVO_SENDER_EMAIL=(source.get("BREVO_SENDER_EMAIL") or "").strip(),
        NEIS_API_KEY=(source.get("NEIS_API_KEY") or "").strip(),
        AI_PROVIDER=(source.get("AI_PROVIDER") or "none").strip().lower(),
        OPENAI_API_KEY=(source.get("OPENAI_API_KEY") or "").strip(),
        GEMINI_API_KEY=(source.get("GEMINI_API_KEY") or "").strip(),
        AI_MODEL=(source.get("AI_MODEL") or "").strip(),
        AI_TIMEOUT_SECONDS=_parse_float(source.get("AI_TIMEOUT_SECONDS"), 30.0),
    )

    if validate:
        cfg.validate_production_secrets()

    return cfg


settings: Settings = load_settings()


def get_settings() -> Settings:
    """전역 Settings 인스턴스를 반환합니다."""
    return settings


def reload_settings(env: Optional[Mapping[str, str]] = None, *, validate: bool = True) -> Settings:
    """환경변수 매핑으로부터 Settings를 다시 로드해 전역 캐시를 갱신합니다."""
    global settings
    settings = load_settings(env=env, validate=validate)
    return settings


def reset_settings_cache() -> Settings:
    """현재 os.environ 기준으로 전역 Settings 캐시를 초기화합니다."""
    return reload_settings(env=None, validate=True)
