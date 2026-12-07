"""
scripts/bootstrap_admin.py - 최초 관리자 계정 1회성 안전 부트스트랩 CLI (SEC-05).

환경변수:
- INITIAL_ADMIN_PASSWORD (필수): 8~72바이트 영문+숫자+특수문자 조합, 기본/플레이스홀더 비밀번호 차단
- INITIAL_ADMIN_ID (선택, 기본값 'admin')
- INITIAL_ADMIN_EMAIL (선택, 기본값 'admin@bssm.hs.kr')
- INITIAL_ADMIN_NAME (선택, 기본값 '관리자')
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import sys
from typing import Any, Dict, Optional
import uuid

_BE_ROOT = Path(__file__).resolve().parents[1]
if str(_BE_ROOT) not in sys.path:
    sys.path.insert(0, str(_BE_ROOT))

from core.config import _BLOCKED_SECRET_PREFIXES  # noqa: E402
from core.database import close_db_pool, init_db_pool  # noqa: E402
from core.exceptions import AppException  # noqa: E402
from core.security import ensure_password_complexity, hash_password_sync  # noqa: E402

try:
    from asyncmy.cursors import DictCursor
except (ImportError, ModuleNotFoundError):  # pragma: no cover
    DictCursor = None  # type: ignore


_DISALLOWED_DEFAULT_PASSWORDS = frozenset({"admin123!", "admin123", "password", "password123!"})


def _cursor_kwargs() -> Dict[str, Any]:
    return {"cursor": DictCursor} if DictCursor is not None else {}


def _validate_admin_password(admin_password: str) -> None:
    pw = (admin_password or "").strip()
    if not pw:
        raise RuntimeError("[FATAL] INITIAL_ADMIN_PASSWORD 환경변수가 설정되지 않았습니다.")
    lowered = pw.lower()
    if lowered in _DISALLOWED_DEFAULT_PASSWORDS or lowered.startswith(_BLOCKED_SECRET_PREFIXES):
        raise RuntimeError("[FATAL] INITIAL_ADMIN_PASSWORD에 기본값 또는 플레이스홀더를 사용할 수 없습니다.")
    try:
        ensure_password_complexity(pw)
    except AppException as exc:
        raise RuntimeError(
            "[FATAL] INITIAL_ADMIN_PASSWORD는 8~72바이트 영문자·숫자·특수문자를 모두 포함해야 합니다."
        ) from exc


async def bootstrap_admin(
    conn: Any,
    *,
    admin_id: Optional[str] = None,
    admin_email: Optional[str] = None,
    admin_name: Optional[str] = None,
    admin_password: Optional[str] = None,
) -> Dict[str, Any]:
    """초기 관리자 계정이 없을 때만 단일 트랜잭션으로 안전하게 생성합니다."""
    resolved_pw = (
        admin_password if admin_password is not None else os.environ.get("INITIAL_ADMIN_PASSWORD", "")
    )
    _validate_admin_password(resolved_pw)

    resolved_id = (admin_id or os.environ.get("INITIAL_ADMIN_ID") or "admin").strip()
    resolved_email = (admin_email or os.environ.get("INITIAL_ADMIN_EMAIL") or "admin@bssm.hs.kr").strip().lower()
    resolved_name = (admin_name or os.environ.get("INITIAL_ADMIN_NAME") or "관리자").strip()
    if not resolved_id or not resolved_email or not resolved_name:
        raise RuntimeError("[FATAL] 관리자 ID, 이메일, 이름은 비어 있을 수 없습니다.")

    async with conn.cursor(**_cursor_kwargs()) as cur:
        await cur.execute(
            "SELECT uuid FROM users WHERE role = 2 AND is_deleted = FALSE LIMIT 1",
        )
        existing = await cur.fetchone()
    if existing:
        return {"created": False, "uuid": str(existing["uuid"])}

    admin_uuid = str(uuid.uuid4())
    pw_hash = hash_password_sync(resolved_pw.strip())

    await conn.autocommit(False)
    try:
        async with conn.cursor(**_cursor_kwargs()) as cur:
            await cur.execute(
                """
                INSERT INTO users (uuid, id, password, email, role, must_change_password)
                VALUES (%s, %s, %s, %s, %s, TRUE)
                """,
                (admin_uuid, resolved_id, pw_hash, resolved_email, 2),
            )
            await cur.execute(
                """
                INSERT INTO teachers (uuid, name, position, grade, class, email, is_deleted)
                VALUES (%s, %s, '일반교사', NULL, NULL, %s, FALSE)
                """,
                (admin_uuid, resolved_name, resolved_email),
            )
        await conn.commit()
    except Exception:
        await conn.rollback()
        raise
    finally:
        try:
            await conn.autocommit(True)
        except Exception:
            pass

    return {"created": True, "uuid": admin_uuid, "id": resolved_id, "email": resolved_email}


async def _run_cli() -> int:
    pool = await init_db_pool()
    try:
        async with pool.acquire() as conn:
            result = await bootstrap_admin(conn)
        if result["created"]:
            print(f"[OK] 초기 관리자 계정이 생성되었습니다 (uuid={result['uuid']}, id={result['id']}).")
        else:
            print(f"[SKIP] 기존 활성 관리자 계정이 이미 존재합니다 (uuid={result['uuid']}).")
        return 0
    finally:
        await close_db_pool()


def main() -> int:
    try:
        return asyncio.run(_run_cli())
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
