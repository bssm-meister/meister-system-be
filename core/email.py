"""
core/email.py - 비동기 이메일/OTP 발송기 (SMTP / Brevo / Console 안전 모드 + PII 마스킹 로깅).
"""

from __future__ import annotations

import html as html_module
import logging
import re
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

import aiosmtplib
import httpx

from core.config import get_settings
from core.exceptions import AppException, ErrorCode

logger = logging.getLogger("meister.email")

EMAIL_REGEX = re.compile(r"^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+$")
_DUMMY_DOMAINS = ("@school.kr", "@example.com", "@test.com", "@test.kr")


def validate_email_format(email: str) -> bool:
    """이메일 주소 형식을 검증합니다."""
    if not email or len(email) < 5 or len(email) > 320:
        return False
    return bool(EMAIL_REGEX.match(email.strip()))


def mask_email(email: str) -> str:
    """로그 출력용 이메일 마스킹 (예: student01@bssm.hs.kr -> st***@bssm.hs.kr)."""
    if not email or "@" not in email:
        return "***"
    local, domain = email.split("@", 1)
    prefix = local[:2] if len(local) >= 2 else local[:1]
    return f"{prefix}***@{domain}"


def _create_otp_html(otp_code: str, user_name: str = "사용자") -> str:
    safe_name = html_module.escape(user_name or "사용자")
    safe_code = html_module.escape(otp_code)
    return f"""<!DOCTYPE html>
<html lang="ko">
<head><meta charset="UTF-8" /><title>본인인증 번호 안내</title></head>
<body style="font-family: sans-serif; background-color: #f6f8fa; padding: 24px;">
  <div style="max-width: 560px; margin: 0 auto; background: #ffffff; padding: 24px; border-radius: 8px;">
    <h2 style="margin: 0 0 16px 0; color: #191c21;">본인인증 번호 안내</h2>
    <p>안녕하세요, {safe_name}님.</p>
    <p>본인확인을 위해 아래 6자리 인증번호를 5분 이내에 입력해 주세요.</p>
    <div style="font-size: 28px; font-weight: 700; letter-spacing: 6px; padding: 16px; background: #f6f8fa; text-align: center; margin: 20px 0;">
      {safe_code}
    </div>
    <p style="font-size: 12px; color: #6e7781;">본인이 요청하지 않았다면 이 메일을 무시해 주세요.</p>
  </div>
</body>
</html>"""


async def _send_via_smtp(to_email: str, subject: str, html_content: str, text_content: str | None = None) -> None:
    cfg = get_settings()
    if not cfg.SMTP_USER or not cfg.SMTP_PASSWORD:
        raise RuntimeError("SMTP 설정(SMTP_USER/SMTP_PASSWORD)이 누락되었습니다.")

    msg = EmailMessage()
    msg["From"] = f"{cfg.SMTP_FROM_NAME} <{cfg.SMTP_USER}>"
    msg["To"] = to_email
    msg["Subject"] = subject

    domain = cfg.SMTP_USER.split("@")[-1] if "@" in cfg.SMTP_USER else "local"
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=domain)
    msg["Auto-Submitted"] = "auto-generated"

    msg.set_content(text_content or "HTML 뷰어를 지원하는 메일 클라이언트에서 확인해 주세요.")
    msg.add_alternative(html_content, subtype="html")

    tls_mode = (cfg.SMTP_TLS_MODE or "auto").strip().lower()
    if tls_mode == "ssl":
        use_tls, start_tls = True, False
    elif tls_mode == "starttls":
        use_tls, start_tls = False, True
    elif tls_mode == "none":
        if cfg.is_production:
            raise RuntimeError("프로덕션 환경에서는 평문 SMTP 연결(SMTP_TLS_MODE=none)을 사용할 수 없습니다.")
        use_tls, start_tls = False, False
    else:  # auto
        if cfg.SMTP_PORT == 465:
            use_tls, start_tls = True, False
        elif cfg.SMTP_PORT == 587:
            use_tls, start_tls = False, True
        else:
            if cfg.is_production:
                raise RuntimeError(
                    f"프로덕션 비표준 SMTP 포트({cfg.SMTP_PORT})는 명시적 SMTP_TLS_MODE(starttls|ssl) 설정이 필수입니다."
                )
            use_tls, start_tls = False, True

    await aiosmtplib.send(
        msg,
        hostname=cfg.SMTP_HOST,
        port=cfg.SMTP_PORT,
        username=cfg.SMTP_USER,
        password=cfg.SMTP_PASSWORD,
        use_tls=use_tls,
        start_tls=start_tls,
        timeout=10,
    )


async def _send_via_brevo(to_email: str, subject: str, html_content: str) -> None:
    cfg = get_settings()
    if not cfg.BREVO_API_KEY:
        raise RuntimeError("BREVO_API_KEY 설정이 누락되었습니다.")

    payload = {
        "sender": {
            "name": cfg.SMTP_FROM_NAME,
            "email": cfg.BREVO_SENDER_EMAIL or cfg.SMTP_USER or "no-reply@bssm.hs.kr",
        },
        "to": [{"email": to_email}],
        "subject": subject,
        "htmlContent": html_content,
    }
    headers = {
        "api-key": cfg.BREVO_API_KEY,
        "Content-Type": "application/json",
    }
    async with httpx.AsyncClient(timeout=10.0, trust_env=False, follow_redirects=False) as client:
        response = await client.post(
            "https://api.brevo.com/v3/smtp/email",
            json=payload,
            headers=headers,
            follow_redirects=False,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"Brevo API HTTP {response.status_code}")


async def send_email(
    to_email: str,
    subject: str,
    html_content: str,
    text_content: str | None = None,
) -> None:
    """설정된 공급자(console/smtp/brevo)를 통해 비동기로 이메일을 발송합니다."""
    if not validate_email_format(to_email):
        raise AppException(ErrorCode.VALIDATION_ERROR, "올바른 이메일 형식이 아닙니다.")

    cfg = get_settings()
    provider = cfg.EMAIL_PROVIDER.strip().lower()
    masked = mask_email(to_email)

    if provider in ("console", "mock") and cfg.is_production:
        raise AppException(ErrorCode.SERVICE_UNAVAILABLE, "프로덕션 환경에서는 콘솔 메일 공급자를 사용할 수 없습니다.")

    is_dummy_domain = any(to_email.lower().endswith(d) for d in _DUMMY_DOMAINS)
    if is_dummy_domain and cfg.is_production:
        raise AppException(
            ErrorCode.VALIDATION_ERROR,
            "운영 환경에서는 테스트/더미 도메인으로 이메일을 발송할 수 없습니다.",
        )

    if is_dummy_domain or provider in ("console", "mock"):
        logger.info("[MAIL_CONSOLE] to=%s subject=%s", masked, subject)
        return

    try:
        if provider == "smtp":
            await _send_via_smtp(to_email, subject, html_content, text_content=text_content)
            logger.info("[MAIL_SENT] provider=smtp to=%s", masked)
            return
        if provider == "brevo":
            await _send_via_brevo(to_email, subject, html_content)
            logger.info("[MAIL_SENT] provider=brevo to=%s", masked)
            return
        raise ValueError(f"Unsupported EMAIL_PROVIDER: {provider}")
    except Exception as exc:
        logger.error("[MAIL_DISPATCH_FAILURE] provider=%s to=%s err=%s", provider, masked, type(exc).__name__)
        raise AppException(ErrorCode.SERVICE_UNAVAILABLE, "이메일 발송 중 일시적인 오류가 발생했습니다.") from exc


async def send_otp_email(to_email: str, otp_code: str, user_name: str = "사용자") -> None:
    """6자리 OTP 인증번호 이메일을 비동기로 발송합니다."""
    cfg = get_settings()
    subject = f"[{cfg.SMTP_FROM_NAME}] 본인인증 번호 안내"
    html_content = _create_otp_html(otp_code, user_name=user_name)
    text_content = f"안녕하세요, {user_name}님. 인증번호는 {otp_code}이며 5분간 유효합니다."
    await send_email(to_email, subject, html_content, text_content=text_content)
