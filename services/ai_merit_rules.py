from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from decimal import Decimal, InvalidOperation
from secrets import token_urlsafe
from typing import Any, Literal
from uuid import uuid4

import httpx
from asyncmy.cursors import DictCursor
from asyncmy.errors import IntegrityError
from pydantic import Field, ValidationError, field_validator
from starlette.concurrency import run_in_threadpool

from core.config import get_settings
from core.exceptions import AppException, ErrorCode
from schemas.common import StrictBaseModel
from schemas.years import Year
from services.ai_criteria_generator import (
    _ACTIVE_JOB_TASKS,
    _BACKGROUND_TASKS,
    MAX_AI_TIMEOUT_SECONDS,
    MIN_AI_TIMEOUT_SECONDS,
    WS_TICKET_TTL_SECONDS,
    _call_openai_criteria,
    _extract_json_object,
    _job_cancel_key,
    _notify_progress,
    _notify_user_pdf_job,
    _write_pdf_job,
    _ws_ticket_key,
    extract_pdf_text,
)
from services.operations import operation, school_year
from services.volunteer_access import lock_actor
from services.volunteer_db import plan_database

logger = logging.getLogger(__name__)


class GeneratedMeritRuleDraft(StrictBaseModel):
    code: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    type: Literal["MERIT", "DEMERIT"]
    name: str = Field(min_length=1, max_length=120, pattern=r"\S")
    points: Decimal = Field(ge=-100, le=100, decimal_places=2, max_digits=5)
    description: str | None = Field(default=None, max_length=300)
    related_area: str | None = Field(default="인성/직업의식", max_length=100)

    @field_validator("points", mode="before")
    @classmethod
    def _coerce_points(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("점수에 Boolean을 사용할 수 없습니다.")  # noqa: TRY004
        if isinstance(value, (int, float)):
            try:
                return Decimal(str(value))
            except InvalidOperation as exc:
                raise ValueError("점수 형식이 올바르지 않습니다.") from exc
        return value


class GeneratedMeritRulesDraft(StrictBaseModel):
    year: int
    model: str
    extracted_pages: int
    rules: list[GeneratedMeritRuleDraft]
    warnings: list[str] = Field(default_factory=list)


class ApplyGeneratedMeritRulesRequest(StrictBaseModel):
    year: Year
    rules: list[GeneratedMeritRuleDraft] = Field(min_length=1, max_length=200)


class ApplyGeneratedMeritRulesResponse(StrictBaseModel):
    applied_count: int
    skipped_count: int


def _build_merit_prompts(year_num: int, extracted_text: str) -> tuple[str, str]:
    system_prompt = (
        "당신은 고등학교 상벌점제 규정(기준표) PDF에서 상점·벌점 생활규정 항목을 추출하는 도우미입니다.\n"
        "반드시 아래 JSON 형식으로만 응답하세요:\n"
        '{"rules":[{"code":"M-01","type":"MERIT","name":"항목명","points":1,'
        '"description":"구분/비고 요약","related_area":"인성/직업의식"}],"warnings":[]}\n'
        "규칙:\n"
        "- 상점은 type=\"MERIT\", points는 양수(예: 1, 2, 3), code는 \"M-01\", \"M-02\" 형식\n"
        "- 벌점은 type=\"DEMERIT\", points는 음수(예: -1, -2, -3, -5, -10), code는 \"D-01\", \"D-02\" 형식\n"
        "- 점수 범위 표기(예: 1~2점, 1~5점, 3~5점), 추가 부여(예: 최대 5점 추가), 교시당 배점(예: 교시당 2점)은 대표 기본점수(최소값)를 points에 넣고 원문 표현을 그대로 description에 적으세요.\n"
        "- 선도위원회/기숙사위원회 즉시 회부 항목처럼 점수가 없는 항목은 warnings에 요약하고 rules에서 제외하거나 -10 등 대표값 없이 제외하세요.\n"
        "- related_area는 가능하면 \"인성/직업의식\"으로 두세요.\n"
        "- warnings에는 관리자 확인이 꼭 필요한 사항만 간결한 1문장씩 최대 5개 이내로 작성하세요."
    )
    user_prompt = (
        f"대상 학년도: {year_num}학년도\n"
        "아래 상벌점제 규정 PDF 텍스트를 분석해 생활규정 목록을 JSON으로 생성하세요.\n\n"
        f"{extracted_text}"
    )
    return system_prompt, user_prompt


async def generate_merit_rules_from_pdf(
    actor: Any,
    ip_address: str | None,
    pdf_bytes: bytes,
    year: int | None = None,
    *,
    progress_cb: Callable[[str, int, str], Awaitable[None]] | None = None,
) -> GeneratedMeritRulesDraft:
    await _notify_progress(progress_cb, "EXTRACTING", 15, "상벌점제 PDF에서 텍스트를 추출하고 있습니다...")
    extracted_pages, extracted_text, warnings = await run_in_threadpool(extract_pdf_text, pdf_bytes)
    cfg = get_settings()
    model = (getattr(cfg, "OPENAI_MODEL", "") or "").strip() or (cfg.AI_MODEL or "").strip() or "gpt-6.1-sol"
    api_key = (cfg.OPENAI_API_KEY or "").strip()
    if not api_key:
        raise AppException(ErrorCode.SERVICE_UNAVAILABLE, "OpenAI API 키가 설정되지 않았습니다.")

    await _notify_progress(progress_cb, "MATCHING_AREAS", 35, f"학년도 정보를 확인하고 있습니다... ({extracted_pages}페이지 · {len(extracted_text):,}자)")
    async with plan_database() as conn, conn.cursor(cursor=DictCursor) as cur:
        await lock_actor(conn, actor)
        year_row = await school_year(cur, year)
        year_num = int(year_row["year"])

    timeout = min(MAX_AI_TIMEOUT_SECONDS, max(float(getattr(cfg, "AI_TIMEOUT_SECONDS", 180.0)), MIN_AI_TIMEOUT_SECONDS))
    system_prompt, user_prompt = _build_merit_prompts(year_num, extracted_text)

    await _notify_progress(progress_cb, "CALLING_AI", 60, "AI가 상벌점제 규정표를 분석해 생활규정을 생성하고 있습니다...")
    try:
        content = await _call_openai_criteria(
            api_key=api_key,
            model=model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            timeout=timeout,
        )
    except (httpx.HTTPError, AppException, ValueError, TypeError, KeyError, IndexError, OSError) as exc:
        logger.warning("AI merit rules PDF generation failed (%s, model=%s)", type(exc).__name__, model)
        raise AppException(ErrorCode.SERVICE_UNAVAILABLE, "AI 생활규정 생성 호출에 실패했습니다.") from exc

    await _notify_progress(progress_cb, "FINALIZING", 85, "생성된 생활규정 항목을 검증하고 있습니다...")

    try:
        parsed_json = _extract_json_object(content)
    except (ValueError, TypeError) as exc:
        raise AppException(ErrorCode.VALIDATION_ERROR, "AI가 생성한 생활규정 형식이 올바르지 않습니다.") from exc

    raw_rules = parsed_json.get("rules") if isinstance(parsed_json, dict) else None
    if not isinstance(raw_rules, list) or not raw_rules:
        raise AppException(ErrorCode.VALIDATION_ERROR, "AI가 생성한 생활규정 형식이 올바르지 않습니다.")

    raw_warnings = parsed_json.get("warnings")
    if isinstance(raw_warnings, list):
        for w in raw_warnings:
            if isinstance(w, str) and w.strip():
                warnings.append(w.strip())

    validated: list[GeneratedMeritRuleDraft] = []
    for raw in raw_rules:
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        rtype = str(item.get("type") or "").strip().upper()
        pts = item.get("points")
        if rtype == "DEMERIT" and isinstance(pts, (int, float)) and pts > 0:
            item["points"] = -pts
        elif rtype == "MERIT" and isinstance(pts, (int, float)) and pts < 0:
            item["points"] = abs(pts)
        try:
            validated.append(GeneratedMeritRuleDraft.model_validate(item))
        except ValidationError as exc:
            logger.debug("Skipping invalid generated merit rule: %s", exc)
            continue

    if not validated:
        raise AppException(ErrorCode.VALIDATION_ERROR, "유효한 생활규정 항목을 추출하지 못했습니다.")

    return GeneratedMeritRulesDraft(
        year=year_num,
        model=model,
        extracted_pages=extracted_pages,
        rules=validated,
        warnings=list(dict.fromkeys(warnings)),
    )


async def apply_merit_rules(
    actor: Any,
    ip_address: str | None,
    body: ApplyGeneratedMeritRulesRequest,
) -> ApplyGeneratedMeritRulesResponse:
    applied = 0
    skipped = 0
    details: dict[str, Any] = {"year": body.year, "requested_count": len(body.rules)}
    async with operation(actor, ip_address, "AI_MERIT_RULES_APPLY", "ACADEMIC_YEAR", body.year, details) as (_, cur):
        await cur.execute("SELECT year_id, status FROM academic_years WHERE year=%s FOR UPDATE", (body.year,))
        year_row = await cur.fetchone()
        if not year_row:
            raise AppException(ErrorCode.NOT_FOUND, "학년도를 찾을 수 없습니다.")
        if year_row["status"] == "CLOSED":
            raise AppException(ErrorCode.INACTIVE_YEAR)
        year_id = int(year_row["year_id"])

        for rule in body.rules:
            pts = -abs(rule.points) if rule.type == "DEMERIT" else abs(rule.points)
            try:
                await cur.execute(
                    """INSERT INTO merit_rules
                    (year_id,rule_code,type,category,title,default_points,description,related_area,is_active)
                    VALUES (%s,%s,%s,'생활규정',%s,%s,%s,%s,TRUE)""",
                    (
                        year_id,
                        rule.code.strip(),
                        rule.type,
                        rule.name.strip(),
                        pts,
                        rule.description,
                        rule.related_area or "인성/직업의식",
                    ),
                )
                applied += 1
            except IntegrityError as exc:
                if exc.args and exc.args[0] == 1062:
                    skipped += 1
                    continue
                raise
        details["applied_count"] = applied
        details["skipped_count"] = skipped
    return ApplyGeneratedMeritRulesResponse(applied_count=applied, skipped_count=skipped)


async def _run_merit_rules_pdf_job(
    redis: Any,
    job_id: str,
    actor: Any,
    ip_address: str | None,
    *,
    pdf_bytes: bytes,
    year: int | None,
) -> None:
    async def _progress(stage: str, progress: int, message: str) -> None:
        if await redis.get(_job_cancel_key(job_id)):
            raise asyncio.CancelledError
        await _write_pdf_job(
            redis,
            job_id,
            {
                "job_id": job_id,
                "actor_uuid": actor.uuid,
                "stage": stage,
                "progress": progress,
                "message": message,
            },
        )

    try:
        draft = await generate_merit_rules_from_pdf(
            actor,
            ip_address,
            pdf_bytes,
            year=year,
            progress_cb=_progress,
        )
        if await redis.get(_job_cancel_key(job_id)):
            return
        await _write_pdf_job(
            redis,
            job_id,
            {
                "job_id": job_id,
                "actor_uuid": actor.uuid,
                "stage": "COMPLETED",
                "progress": 100,
                "message": "상벌점제 PDF 기반 생활규정 초안 생성이 완료되었습니다.",
                "result": draft.model_dump(mode="json"),
            },
        )
        await _notify_user_pdf_job(
            actor.uuid,
            "AI 생활규정 초안 생성 완료",
            f"{draft.year}학년도 상벌점제 PDF 분석이 완료되어 생활규정 초안 {len(draft.rules)}건을 생성했습니다.",
            job_id,
        )
    except asyncio.CancelledError:
        await _write_pdf_job(
            redis,
            job_id,
            {
                "job_id": job_id,
                "actor_uuid": actor.uuid,
                "stage": "CANCELLED",
                "progress": 100,
                "message": "AI 분석이 중단되었습니다.",
            },
        )
        return
    except AppException as exc:
        await _write_pdf_job(
            redis,
            job_id,
            {
                "job_id": job_id,
                "actor_uuid": actor.uuid,
                "stage": "FAILED",
                "progress": 100,
                "message": exc.message,
                "error": exc.message,
            },
        )
        await _notify_user_pdf_job(actor.uuid, "AI 생활규정 초안 생성 실패", exc.message, job_id)
    except Exception as exc:
        logger.exception("Unexpected failure in AI merit rules PDF job %s: %s", job_id, type(exc).__name__)
        await _write_pdf_job(
            redis,
            job_id,
            {
                "job_id": job_id,
                "actor_uuid": actor.uuid,
                "stage": "FAILED",
                "progress": 100,
                "message": "AI 생활규정 생성 호출에 실패했습니다.",
                "error": "AI 생활규정 생성 호출에 실패했습니다.",
            },
        )
        await _notify_user_pdf_job(
            actor.uuid,
            "AI 생활규정 초안 생성 실패",
            "AI 생활규정 생성 호출에 실패했습니다.",
            job_id,
        )


async def start_merit_rules_pdf_job(
    redis: Any,
    actor: Any,
    ip_address: str | None,
    *,
    pdf_bytes: bytes,
    year: int | None = None,
) -> dict[str, Any]:
    job_id = str(uuid4())
    ws_ticket = token_urlsafe(24)
    await _write_pdf_job(
        redis,
        job_id,
        {
            "job_id": job_id,
            "actor_uuid": actor.uuid,
            "stage": "QUEUED",
            "progress": 5,
            "message": "상벌점제 PDF 분석 작업을 준비하고 있습니다...",
        },
    )
    await redis.setex(_ws_ticket_key(ws_ticket), WS_TICKET_TTL_SECONDS, actor.uuid)
    task = asyncio.create_task(
        _run_merit_rules_pdf_job(
            redis,
            job_id,
            actor,
            ip_address,
            pdf_bytes=pdf_bytes,
            year=year,
        )
    )
    _BACKGROUND_TASKS.add(task)
    _ACTIVE_JOB_TASKS[job_id] = task

    def _cleanup(done_task: asyncio.Task[Any]) -> None:
        _BACKGROUND_TASKS.discard(done_task)
        _ACTIVE_JOB_TASKS.pop(job_id, None)

    task.add_done_callback(_cleanup)
    return {"job_id": job_id, "ws_ticket": ws_ticket, "status": "QUEUED"}
