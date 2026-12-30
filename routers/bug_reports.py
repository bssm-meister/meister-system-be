import json
from typing import Any

from asyncmy.cursors import DictCursor
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from core.audit import record_audit_log
from core.authorization import Actor, require_roles
from core.circuit_breaker import StrictRedisWrapper
from core.database import get_db, get_redis
from core.security import check_rate_limit, get_client_ip
from schemas.common import SrFormat, StrictBaseModel

router = APIRouter(tags=["Support - Bug Reports"])


class BugReportCreate(StrictBaseModel):
    title: str = Field(min_length=2, max_length=120, pattern=r"\S")
    description: str = Field(min_length=5, max_length=2000, pattern=r"\S")
    page_path: str | None = Field(default=None, max_length=200)


class BugReportSubmitted(BaseModel):
    submitted: bool = True


class BugReportItem(BaseModel):
    id: int
    created_at: str
    reporter_id: str | None
    reporter_role: str | None
    title: str
    description: str
    page_path: str | None = None


@router.post("/bug-reports", status_code=201)
async def create_bug_report(
    body: BugReportCreate,
    request: Request,
    actor: Actor = Depends(require_roles("student", "teacher", "admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[BugReportSubmitted]:
    await check_rate_limit(redis, f"rl:bug-report:{actor.uuid}", limit=10, window_seconds=300)
    await record_audit_log(
        conn,
        actor=actor,
        action_type="BUG_REPORT",
        target_type="bug_reports",
        target_id=0,
        ip_address=get_client_ip(request),
        details={
            "title": body.title.strip(),
            "description": body.description.strip(),
            "page_path": (body.page_path or "").strip() or None,
            "reporter_role": actor.role,
        },
        raise_on_error=True,
    )
    return SrFormat.ok(
        data=BugReportSubmitted(submitted=True),
        status_code=201,
        message="버그 신고가 접수되었습니다. 감사합니다.",
    )


@router.get("/admin/bug-reports")
async def list_bug_reports(
    actor: Actor = Depends(require_roles("admin")),
    conn: Any = Depends(get_db),
    redis: StrictRedisWrapper = Depends(get_redis),
) -> SrFormat[list[BugReportItem]]:
    await check_rate_limit(redis, f"rl:bug-report-list:{actor.uuid}", limit=60, window_seconds=60)
    async with conn.cursor(cursor=DictCursor) as cur:
        await cur.execute(
            """SELECT log_id, created_at, actor_id, details
            FROM system_audit_logs
            WHERE action_type='BUG_REPORT'
            ORDER BY created_at DESC
            LIMIT 100"""
        )
        rows = await cur.fetchall()
    items: list[BugReportItem] = []
    for row in rows:
        raw = row.get("details")
        if isinstance(raw, (str, bytes)):
            try:
                details = json.loads(raw)
            except (ValueError, TypeError):
                details = {}
        elif isinstance(raw, dict):
            details = raw
        else:
            details = {}
        created = row.get("created_at")
        items.append(
            BugReportItem(
                id=int(row["log_id"]),
                created_at=created.isoformat() if hasattr(created, "isoformat") else str(created or ""),
                reporter_id=row.get("actor_id"),
                reporter_role=details.get("reporter_role"),
                title=str(details.get("title") or "(제목 없음)"),
                description=str(details.get("description") or ""),
                page_path=details.get("page_path"),
            )
        )
    return SrFormat.ok(data=items, message="버그 신고 내역을 조회했습니다.")
