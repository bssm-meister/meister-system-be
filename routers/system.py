"""
routers/system.py - Part A 관리자 운영, 코드북, 감사 로그, 스토리지 GC 및 알림 카운트 라우터.
(AUTH-12, AUDIT-01, SYS-02, STOR-GC, SYS-PURGE, notifications/unread-count)
"""

from __future__ import annotations

import secrets
import string
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Query, Request

try:
    from asyncmy.cursors import DictCursor
except (ImportError, ModuleNotFoundError):  # pragma: no cover
    DictCursor = None  # type: ignore

from core.audit import record_audit_log
from core.authorization import Actor, get_current_user, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.exceptions import AppException, ErrorCode
from core.pagination import build_page_metadata
from core.security import get_client_ip, hash_password, revoke_all_user_tokens
from core.storage import find_and_clean_orphan_files
from schemas.auth import StorageGcRequest, SystemPurgeRequest
from schemas.common import SrFormat

system_router = APIRouter(tags=["Part A - Platform & Auth"])

_AUDIT_SORT_MAP: Dict[tuple[str, str], str] = {
    ("created_at", "desc"): "created_at DESC, log_id DESC",
    ("created_at", "asc"): "created_at ASC, log_id ASC",
    ("log_id", "desc"): "log_id DESC",
    ("log_id", "asc"): "log_id ASC",
    ("action_type", "desc"): "action_type DESC, log_id DESC",
    ("action_type", "asc"): "action_type ASC, log_id ASC",
}


def _cursor_kwargs() -> Dict[str, Any]:
    return {"cursor": DictCursor} if DictCursor is not None else {}


def _generate_temp_password(length: int = 12) -> str:
    """복잡도 정책(영문 대소문자+숫자+특수문자)을 보장하는 암호학적 임시 비밀번호를 생성합니다."""
    uppers = string.ascii_uppercase
    lowers = string.ascii_lowercase
    digits = string.digits
    specials = "!@#$%^&*"
    all_chars = uppers + lowers + digits + specials
    chars = [
        secrets.choice(uppers),
        secrets.choice(lowers),
        secrets.choice(digits),
        secrets.choice(specials),
    ] + [secrets.choice(all_chars) for _ in range(max(4, length - 4))]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


@system_router.post("/admin/users/{user_uuid}/reset-password")
async def admin_reset_password(
    user_uuid: str,
    request: Request,
    actor: Actor = Depends(require_roles("admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> Dict[str, Any]:
    """[AUTH-12] 관리자 비밀번호 강제 초기화 (must_change_password=TRUE, 전역 세션 무효화)."""
    async with conn.cursor(**_cursor_kwargs()) as cur:
        await cur.execute(
            "SELECT uuid, id FROM users WHERE uuid = %s AND is_deleted = FALSE LIMIT 1",
            (user_uuid,),
        )
        target = await cur.fetchone()
    if not target:
        raise AppException(ErrorCode.USER_NOT_FOUND, "대상 사용자를 찾을 수 없습니다.")

    temp_pw = _generate_temp_password(12)
    pw_hash = await hash_password(temp_pw)

    async with conn.cursor(**_cursor_kwargs()) as cur:
        await cur.execute(
            """
            UPDATE users
            SET password = %s,
                must_change_password = TRUE,
                password_reset_by = %s
            WHERE uuid = %s AND is_deleted = FALSE
            """,
            (pw_hash, actor.uuid, user_uuid),
        )

    await revoke_all_user_tokens(redis, user_uuid)
    await record_audit_log(
        conn,
        actor=actor,
        action_type="ADMIN_PASSWORD_RESET",
        target_type="users",
        target_id=user_uuid,
        target_name=target["id"],
        ip_address=get_client_ip(request),
    )

    return SrFormat.ok(
        data={
            "user_uuid": user_uuid,
            "login_id": target["id"],
            "temp_password": temp_pw,
            "must_change_password": True,
        },
        message="비밀번호가 성공적으로 초기화되었습니다.",
    ).model_dump()


@system_router.get("/admin/audit-logs")
async def list_audit_logs(
    action_type: Optional[str] = Query(default=None, description="행위 구분 필터"),
    actor_role: Optional[str] = Query(default=None, description="행위자 역할 (student|teacher|admin)"),
    keyword: Optional[str] = Query(default=None, description="행위자 ID/이름 검색어"),
    start_date: Optional[str] = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$", description="시작일"),
    end_date: Optional[str] = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$", description="종료일"),
    sort_by: str = Query(default="created_at", description="정렬 필드"),
    sort_direction: str = Query(default="desc", description="정렬 방향 (asc|desc)"),
    page: int = Query(default=1, ge=1, description="페이지 번호"),
    size: int = Query(default=20, ge=1, le=100, description="페이지 크기"),
    _actor: Actor = Depends(require_roles("admin")),
    conn: Any = Depends(get_db),
) -> Dict[str, Any]:
    """[AUDIT-01] 통합 감사 로그 목록 페이징 조회 (관리자 전용)."""
    sort_key = sort_by.strip()
    sort_dir = sort_direction.strip().lower()
    if (sort_key, sort_dir) not in _AUDIT_SORT_MAP:
        raise AppException(ErrorCode.VALIDATION_ERROR, "지원하지 않는 감사 로그 정렬 기준입니다.")

    kw_pattern = f"%{keyword.strip()}%" if keyword and keyword.strip() else None
    act_filter = action_type.strip() if action_type and action_type.strip() else None
    role_filter = actor_role.strip().lower() if actor_role and actor_role.strip() else None
    start_dt = start_date.strip() if start_date else None
    end_dt = end_date.strip() if end_date else None

    offset = (page - 1) * size
    filter_params = (
        act_filter, act_filter,
        role_filter, role_filter,
        kw_pattern, kw_pattern, kw_pattern,
        start_dt, start_dt,
        end_dt, end_dt,
    )

    async with conn.cursor(**_cursor_kwargs()) as cur:
        await cur.execute(
            """
            SELECT COUNT(*) AS total
            FROM system_audit_logs
            WHERE (%s IS NULL OR action_type = %s)
              AND (%s IS NULL OR actor_role = %s)
              AND (%s IS NULL OR actor_id LIKE %s OR actor_name LIKE %s)
              AND (%s IS NULL OR DATE(created_at) >= %s)
              AND (%s IS NULL OR DATE(created_at) <= %s)
            """,
            filter_params,
        )
        cnt_row = await cur.fetchone()
        total = int(cnt_row["total"]) if cnt_row else 0

        if (sort_key, sort_dir) == ("created_at", "asc"):
            select_sql = """
                SELECT log_id, actor_uuid, actor_id, actor_name, actor_role,
                       action_type, target_type, target_id, target_name,
                       ip_address, details, created_at
                FROM system_audit_logs
                WHERE (%s IS NULL OR action_type = %s)
                  AND (%s IS NULL OR actor_role = %s)
                  AND (%s IS NULL OR actor_id LIKE %s OR actor_name LIKE %s)
                  AND (%s IS NULL OR DATE(created_at) >= %s)
                  AND (%s IS NULL OR DATE(created_at) <= %s)
                ORDER BY created_at ASC, log_id ASC
                LIMIT %s OFFSET %s
            """
        elif (sort_key, sort_dir) == ("log_id", "asc"):
            select_sql = """
                SELECT log_id, actor_uuid, actor_id, actor_name, actor_role,
                       action_type, target_type, target_id, target_name,
                       ip_address, details, created_at
                FROM system_audit_logs
                WHERE (%s IS NULL OR action_type = %s)
                  AND (%s IS NULL OR actor_role = %s)
                  AND (%s IS NULL OR actor_id LIKE %s OR actor_name LIKE %s)
                  AND (%s IS NULL OR DATE(created_at) >= %s)
                  AND (%s IS NULL OR DATE(created_at) <= %s)
                ORDER BY log_id ASC
                LIMIT %s OFFSET %s
            """
        elif (sort_key, sort_dir) == ("log_id", "desc"):
            select_sql = """
                SELECT log_id, actor_uuid, actor_id, actor_name, actor_role,
                       action_type, target_type, target_id, target_name,
                       ip_address, details, created_at
                FROM system_audit_logs
                WHERE (%s IS NULL OR action_type = %s)
                  AND (%s IS NULL OR actor_role = %s)
                  AND (%s IS NULL OR actor_id LIKE %s OR actor_name LIKE %s)
                  AND (%s IS NULL OR DATE(created_at) >= %s)
                  AND (%s IS NULL OR DATE(created_at) <= %s)
                ORDER BY log_id DESC
                LIMIT %s OFFSET %s
            """
        elif (sort_key, sort_dir) == ("action_type", "asc"):
            select_sql = """
                SELECT log_id, actor_uuid, actor_id, actor_name, actor_role,
                       action_type, target_type, target_id, target_name,
                       ip_address, details, created_at
                FROM system_audit_logs
                WHERE (%s IS NULL OR action_type = %s)
                  AND (%s IS NULL OR actor_role = %s)
                  AND (%s IS NULL OR actor_id LIKE %s OR actor_name LIKE %s)
                  AND (%s IS NULL OR DATE(created_at) >= %s)
                  AND (%s IS NULL OR DATE(created_at) <= %s)
                ORDER BY action_type ASC, log_id ASC
                LIMIT %s OFFSET %s
            """
        elif (sort_key, sort_dir) == ("action_type", "desc"):
            select_sql = """
                SELECT log_id, actor_uuid, actor_id, actor_name, actor_role,
                       action_type, target_type, target_id, target_name,
                       ip_address, details, created_at
                FROM system_audit_logs
                WHERE (%s IS NULL OR action_type = %s)
                  AND (%s IS NULL OR actor_role = %s)
                  AND (%s IS NULL OR actor_id LIKE %s OR actor_name LIKE %s)
                  AND (%s IS NULL OR DATE(created_at) >= %s)
                  AND (%s IS NULL OR DATE(created_at) <= %s)
                ORDER BY action_type DESC, log_id DESC
                LIMIT %s OFFSET %s
            """
        else:
            select_sql = """
                SELECT log_id, actor_uuid, actor_id, actor_name, actor_role,
                       action_type, target_type, target_id, target_name,
                       ip_address, details, created_at
                FROM system_audit_logs
                WHERE (%s IS NULL OR action_type = %s)
                  AND (%s IS NULL OR actor_role = %s)
                  AND (%s IS NULL OR actor_id LIKE %s OR actor_name LIKE %s)
                  AND (%s IS NULL OR DATE(created_at) >= %s)
                  AND (%s IS NULL OR DATE(created_at) <= %s)
                ORDER BY created_at DESC, log_id DESC
                LIMIT %s OFFSET %s
            """

        await cur.execute(select_sql, (*filter_params, size, offset))
        rows = list(await cur.fetchall() or [])

    return SrFormat.ok(
        data=rows,
        message="감사 로그를 조회했습니다.",
        metadata=build_page_metadata(page=page, size=size, total_elements=total),
    ).model_dump()


@system_router.get("/codebook")
async def get_codebook(
    _actor: Actor = Depends(get_current_user),
    conn: Any = Depends(get_db),
) -> Dict[str, Any]:
    """[SYS-02] 프론트엔드 드롭다운용 전역 코드북 조회 (부서/교과 폐지 반영)."""
    async with conn.cursor(**_cursor_kwargs()) as cur:
        await cur.execute("SELECT year FROM academic_years ORDER BY year DESC")
        year_rows = await cur.fetchall() or []

        await cur.execute(
            """
            SELECT rule_code, title, type, default_points
            FROM merit_rules
            WHERE is_active = TRUE
            ORDER BY display_order ASC, rule_id ASC
            """
        )
        rule_rows = await cur.fetchall() or []

    years: List[int] = [int(r["year"]) for r in year_rows if r.get("year") is not None]
    merit_rules = [
        {
            "code": r["rule_code"],
            "name": r["title"],
            "type": r["type"],
            "points": float(r["default_points"]),
        }
        for r in rule_rows
    ]

    return SrFormat.ok(
        data={
            "years": years,
            "positions": ["정담임", "부담임", "일반교사"],
            "delegated_permissions": [
                "EXCEL_UPLOAD",
                "BATCH_CONFIRM",
                "COMMITTEE_DELIBERATE",
                "DEMERIT_ALERT_RECEIVER",
            ],
            "merit_rules": merit_rules,
        },
        message="전역 코드북 데이터를 조회했습니다.",
    ).model_dump()


@system_router.post("/admin/storage/gc")
async def run_storage_gc(
    req: StorageGcRequest,
    request: Request,
    actor: Actor = Depends(require_roles("admin")),
    conn: Any = Depends(get_db),
) -> Dict[str, Any]:
    """[STOR-GC] DB 미참조 1시간 경과 스토리지 고아 파일 정리 (관리자 전용)."""
    summary = await find_and_clean_orphan_files(
        conn,
        max_age_seconds=req.max_age_seconds,
        dry_run=req.dry_run,
    )
    await record_audit_log(
        conn,
        actor=actor,
        action_type="STORAGE_GC",
        target_type="storage",
        ip_address=get_client_ip(request),
        details=summary,
    )
    return SrFormat.ok(
        data=summary,
        message="스토리지 고아 파일 정리가 완료되었습니다.",
    ).model_dump()


@system_router.post("/admin/system/purge")
async def purge_soft_deleted_records(
    req: SystemPurgeRequest,
    request: Request,
    actor: Actor = Depends(require_roles("admin")),
    conn: Any = Depends(get_db),
) -> Dict[str, Any]:
    """[SYS-PURGE] 보관 기한이 만료된 소프트 삭제 레코드 영구 정리 (관리자 전용)."""
    results: Dict[str, int] = {
        "expired_students": 0,
        "deleted_submissions": 0,
        "deleted_volunteer_plans": 0,
        "deleted_volunteer_records": 0,
        "deleted_merits": 0,
    }

    async with conn.cursor(**_cursor_kwargs()) as cur:
        await cur.execute(
            "SELECT COUNT(*) AS cnt FROM students WHERE retention_until IS NOT NULL AND retention_until < CURDATE()"
        )
        results["expired_students"] = int((await cur.fetchone() or {}).get("cnt", 0))

        await cur.execute(
            "SELECT COUNT(*) AS cnt FROM submissions WHERE is_deleted = TRUE AND updated_at < DATE_SUB(NOW(), INTERVAL %s DAY)",
            (req.retention_days,),
        )
        results["deleted_submissions"] = int((await cur.fetchone() or {}).get("cnt", 0))

        await cur.execute(
            "SELECT COUNT(*) AS cnt FROM volunteer_plans WHERE is_deleted = TRUE AND updated_at < DATE_SUB(NOW(), INTERVAL %s DAY)",
            (req.retention_days,),
        )
        results["deleted_volunteer_plans"] = int((await cur.fetchone() or {}).get("cnt", 0))

        await cur.execute(
            "SELECT COUNT(*) AS cnt FROM volunteer_records WHERE is_deleted = TRUE AND updated_at < DATE_SUB(NOW(), INTERVAL %s DAY)",
            (req.retention_days,),
        )
        results["deleted_volunteer_records"] = int((await cur.fetchone() or {}).get("cnt", 0))

        await cur.execute(
            "SELECT COUNT(*) AS cnt FROM merits WHERE is_deleted = TRUE AND created_at < DATE_SUB(NOW(), INTERVAL %s DAY)",
            (req.retention_days,),
        )
        results["deleted_merits"] = int((await cur.fetchone() or {}).get("cnt", 0))

    if not req.dry_run:
        await conn.autocommit(False)
        try:
            async with conn.cursor(**_cursor_kwargs()) as cur:
                await cur.execute(
                    """
                    DELETE sl FROM submissions_logs sl
                    JOIN submissions s ON sl.submission_id = s.submission_id
                    WHERE s.is_deleted = TRUE AND s.updated_at < DATE_SUB(NOW(), INTERVAL %s DAY)
                    """,
                    (req.retention_days,),
                )
                await cur.execute(
                    "DELETE FROM submissions WHERE is_deleted = TRUE AND updated_at < DATE_SUB(NOW(), INTERVAL %s DAY)",
                    (req.retention_days,),
                )
                await cur.execute(
                    "DELETE FROM volunteer_records WHERE is_deleted = TRUE AND updated_at < DATE_SUB(NOW(), INTERVAL %s DAY)",
                    (req.retention_days,),
                )
                await cur.execute(
                    "DELETE FROM volunteer_plans WHERE is_deleted = TRUE AND updated_at < DATE_SUB(NOW(), INTERVAL %s DAY)",
                    (req.retention_days,),
                )
                await cur.execute(
                    """
                    DELETE ml FROM merits_log ml
                    JOIN merits m ON ml.merits_point_id = m.merits_point_id
                    WHERE m.is_deleted = TRUE AND m.created_at < DATE_SUB(NOW(), INTERVAL %s DAY)
                    """,
                    (req.retention_days,),
                )
                await cur.execute(
                    "DELETE FROM merits WHERE is_deleted = TRUE AND created_at < DATE_SUB(NOW(), INTERVAL %s DAY)",
                    (req.retention_days,),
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

    await record_audit_log(
        conn,
        actor=actor,
        action_type="SYSTEM_PURGE",
        target_type="system",
        ip_address=get_client_ip(request),
        details={"dry_run": req.dry_run, "retention_days": req.retention_days, **results},
    )

    return SrFormat.ok(
        data={"dry_run": req.dry_run, **results},
        message="보관 기한 만료 데이터 정리가 완료되었습니다." if not req.dry_run else "영구 정리 대상 시뮬레이션 결과를 조회했습니다.",
    ).model_dump()


@system_router.get("/notifications/unread-count")
async def get_unread_notification_count(
    actor: Actor = Depends(get_current_user),
    conn: Any = Depends(get_db),
) -> Dict[str, Any]:
    """[NOTIF-COUNT] 현재 사용자의 읽지 않은 알림 개수를 조회합니다."""
    async with conn.cursor(**_cursor_kwargs()) as cur:
        await cur.execute(
            "SELECT COUNT(*) AS cnt FROM notifications WHERE recipient_uuid = %s AND is_read = FALSE",
            (actor.uuid,),
        )
        row = await cur.fetchone()
    cnt = int(row["cnt"]) if row else 0
    return SrFormat.ok(
        data={"unread_count": cnt},
        message="읽지 않은 알림 개수를 조회했습니다.",
    ).model_dump()
