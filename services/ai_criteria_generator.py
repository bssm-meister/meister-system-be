from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable
from io import BytesIO
from secrets import token_urlsafe
from typing import Any
from uuid import uuid4

import httpx
from asyncmy.cursors import DictCursor
from pypdf import PdfReader
from pypdf.errors import PdfReadError
from starlette.concurrency import run_in_threadpool

from core.config import get_settings
from core.exceptions import AppException, ErrorCode
from core.security_utils import safe_http_request
from schemas.ai_criteria import (
    ApplyGeneratedCriteriaRequest,
    ApplyGeneratedCriteriaResponse,
    GeneratedCriteriaDraft,
    GeneratedCriteriaItemDraft,
    is_designated_hourly_item,
)
from schemas.criteria_item_creation import CreatedCriteriaItem
from services.operations import operation, school_year
from services.volunteer_access import lock_actor
from services.volunteer_db import plan_database

MAX_PDF_BYTES = 10 * 1024 * 1024
MAX_PDF_PAGES = 50
MAX_EXTRACTED_CHARS = 30_000
MAX_AI_TIMEOUT_SECONDS = 240.0
MIN_AI_TIMEOUT_SECONDS = 180.0
JOB_TTL_SECONDS = 600
WS_TICKET_TTL_SECONDS = 120

logger = logging.getLogger(__name__)
_BACKGROUND_TASKS: set[asyncio.Task[Any]] = set()
_ACTIVE_JOB_TASKS: dict[str, asyncio.Task[Any]] = {}
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)

_LEADING_INDEX_RE = re.compile(r"^[①-⑩\d\s.)\]]+")
_TRAILING_META_RE = re.compile(r"(?:\([^)]*\)|\[[^\]]*\])\s*$")
_AREA_STRIP_RE = re.compile(r"[\s/·•\-_]+")


def normalize_area_name(name: str | None) -> str:
    if not name:
        return ""
    cleaned = name.strip()
    while True:
        updated = _LEADING_INDEX_RE.sub("", cleaned).strip()
        updated = _TRAILING_META_RE.sub("", updated).strip()
        if updated == cleaned:
            break
        cleaned = updated
    return _AREA_STRIP_RE.sub("", cleaned).casefold()


def match_area_id(
    areas: list[dict[str, Any]],
    area_name: str,
    effective_grade: int,
) -> int | None:
    if not areas:
        return None
    needle = normalize_area_name(area_name)
    if not needle:
        return None

    def _find_in_candidates(candidates: list[dict[str, Any]]) -> int | None:
        for area in candidates:
            if normalize_area_name(area.get("name")) == needle:
                return int(area["area_id"])
        for area in candidates:
            cand = normalize_area_name(area.get("name"))
            if cand and (needle in cand or cand in needle):
                return int(area["area_id"])
        return None

    if effective_grade in (1, 2, 3):
        matched = _find_in_candidates([a for a in areas if a.get("grade") == effective_grade])
        if matched is not None:
            return matched
    common_matched = _find_in_candidates([a for a in areas if a.get("grade") == 0])
    if common_matched is not None:
        return common_matched
    return _find_in_candidates(areas)


def extract_pdf_text(data: bytes) -> tuple[int, str, list[str]]:
    if not data or not data.startswith(b"%PDF-"):
        raise AppException(ErrorCode.INVALID_FILE_TYPE, "유효한 PDF 파일 형식이 아닙니다.")
    if len(data) > MAX_PDF_BYTES:
        raise AppException(ErrorCode.FILE_TOO_LARGE, "PDF 파일 크기는 10MB를 초과할 수 없습니다.")

    try:
        reader = PdfReader(BytesIO(data))
        page_count = len(reader.pages)
    except (PdfReadError, Exception) as exc:
        raise AppException(ErrorCode.INVALID_FILE_TYPE, "PDF 파일을 읽을 수 없습니다.") from exc

    if page_count == 0:
        raise AppException(ErrorCode.VALIDATION_ERROR, "PDF에 페이지가 없습니다.")
    if page_count > MAX_PDF_PAGES:
        raise AppException(ErrorCode.VALIDATION_ERROR, f"PDF 페이지는 최대 {MAX_PDF_PAGES}페이지까지만 지원합니다.")

    chunks: list[str] = []
    for page in reader.pages:
        try:
            text = (page.extract_text() or "").strip()
        except Exception as exc:
            raise AppException(ErrorCode.INVALID_FILE_TYPE, "PDF 텍스트 추출 중 오류가 발생했습니다.") from exc
        if text:
            chunks.append(text)

    combined = "\n\n".join(chunks).strip()
    if not combined:
        raise AppException(ErrorCode.VALIDATION_ERROR, "PDF에서 텍스트를 추출할 수 없습니다.")

    warnings: list[str] = []
    if len(combined) > MAX_EXTRACTED_CHARS:
        combined = combined[:MAX_EXTRACTED_CHARS]
        warnings.append("PDF 본문이 길어 앞부분 30,000자 기준으로 세부 내용을 생성했습니다.")

    return page_count, combined, warnings


def _build_prompts(extracted_text: str, year_num: int, grade: int | None, area_names: list[str]) -> tuple[str, str]:
    area_hint = ", ".join(area_names) if area_names else "직업기초능력, 전문기술역량, 인성/직업의식, 인문학적 소양, 외국어 능력"
    grade_hint = f"대상 학년은 {grade}학년입니다." if grade in (1, 2, 3) else "학년별 또는 공통(0) 대상을 구분해 추출하세요."
    system_prompt = (
        "당신은 고등학교 마이스터 역량인증제 운영계획 PDF에서 세부 평가 항목을 추출하는 도우미입니다.\n"
        "반드시 아래 JSON 형식으로만 응답하세요:\n"
        '{"items":[{"area_name":"영역명","name":"세부항목명","target_grade":0,"max_score":10,'
        '"scoring_type":1,"requires_evidence":true,"rule_config":{"type":"FIXED","score":10}}],"warnings":[]}\n'
        "규칙:\n"
        f"- area_name은 가능하면 다음 표준 영역명 중 하나로 맞추세요: {area_hint}\n"
        "- scoring_type은 1(고정점수형: FIXED), 3(구간/등급표 환산: LOOKUP_TABLE), 4(시간비례 누적: HOURLY_ACCUMULATED)만 허용됩니다.\n"
        "- scoring_type=4는 항목명에 '봉사'가 포함된 봉사활동 항목에만 사용할 수 있습니다.\n"
        "- scoring_type=1일 때 rule_config는 {\"type\":\"FIXED\",\"score\":점수} 형식입니다.\n"
        "- scoring_type=3일 때 rule_config는 {\"type\":\"LOOKUP_TABLE\",\"table\":[{\"label\":\"등급명\",\"score\":점수}]} 형식입니다.\n"
        "- scoring_type=4일 때 rule_config는 {\"type\":\"HOURLY_ACCUMULATED\",\"unit_score\":시간당점수,\"max_score\":최대점수} 형식입니다.\n"
        "- target_grade는 0(공통), 1, 2, 3 중 하나입니다.\n"
        "- max_score는 0 이상 999.99 이하 숫자입니다.\n"
        "- 같은 하위 요소의 상한을 공유하는 여러 항목(예: 외국어 공인인증 자격 취득 30점 [TOEIC/TOEIC Speaking/HSK/JLPT], 영어과 행사 참여 25점 [영어 말하기/단어왕/영어 캠프/입상 가산점], 인문교과 대회 10점, 체육활동 10점 등)은 각 item에 \"group_name\":\"그룹명\",\"group_max_score\":공유상한점수 를 함께 지정하세요. 단일 항목이면 생략하거나 null로 두세요.\n"
        "- 각 item 객체에는 area_name, name, target_grade, max_score, scoring_type, requires_evidence, rule_config(및 공유 상한 시 group_name, group_max_score) 필드만 포함하세요.\n"
        "- warnings에는 관리자 확인이 꼭 필요한 핵심 사항만 간결한 1문장씩 최대 5개 이내로 요약하세요."
    )
    user_prompt = (
        f"대상 학년도: {year_num}학년도\n"
        f"{grade_hint}\n"
        "아래 운영계획 PDF 텍스트를 분석해 세부 인증 항목 초안을 JSON으로 생성하세요.\n\n"
        f"{extracted_text}"
    )
    return system_prompt, user_prompt


def _extract_json_object(content: str) -> Any:
    cleaned = _CODE_FENCE_RE.sub("", content.strip()).strip()
    try:
        return json.loads(cleaned)
    except (ValueError, TypeError):
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            return json.loads(cleaned[start : end + 1])
        raise


async def _notify_progress(
    progress_cb: Callable[[str, int, str], Awaitable[None]] | None,
    stage: str,
    progress: int,
    message: str,
) -> None:
    if progress_cb is not None:
        await progress_cb(stage, progress, message)


async def _call_openai_criteria(
    *,
    api_key: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    timeout: float,
) -> str:
    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "response_format": {"type": "json_object"},
    }
    headers = {"Authorization": f"Bearer {api_key}"}

    async with asyncio.timeout(timeout):
        try:
            response = await safe_http_request(
                "POST",
                "https://api.openai.com/v1/chat/completions",
                headers=headers,
                json=payload,
                allowed_hosts=["api.openai.com"],
                timeout=timeout,
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 400 and "response_format" in payload:
                retry_payload = {k: v for k, v in payload.items() if k != "response_format"}
                response = await safe_http_request(
                    "POST",
                    "https://api.openai.com/v1/chat/completions",
                    headers=headers,
                    json=retry_payload,
                    allowed_hosts=["api.openai.com"],
                    timeout=timeout,
                )
                response.raise_for_status()
            else:
                raise
        body = response.json()
        content = body["choices"][0]["message"]["content"]
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Empty model content")
        return content


async def generate_from_pdf(
    actor: Any,
    ip_address: str | None,
    *,
    file_bytes: bytes,
    filename: str | None,
    year: int | None = None,
    grade: int | None = None,
    progress_cb: Callable[[str, int, str], Awaitable[None]] | None = None,
) -> GeneratedCriteriaDraft:
    if not (filename or "").strip().lower().endswith(".pdf"):
        raise AppException(ErrorCode.INVALID_FILE_TYPE, "PDF 파일(.pdf)만 업로드할 수 있습니다.")

    await _notify_progress(progress_cb, "EXTRACTING", 15, "PDF 텍스트를 추출하고 있습니다...")
    extracted_pages, extracted_text, warnings = await run_in_threadpool(extract_pdf_text, file_bytes)

    cfg = get_settings()
    model = (getattr(cfg, "OPENAI_MODEL", "") or "").strip() or (cfg.AI_MODEL or "").strip() or "gpt-6.1-sol"
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", model):
        raise AppException(ErrorCode.VALIDATION_ERROR, "유효하지 않은 AI 모델 설정입니다.")
    if not (cfg.OPENAI_API_KEY or "").strip():
        raise AppException(ErrorCode.SERVICE_UNAVAILABLE, "OpenAI API 키가 설정되지 않았습니다.")

    await _notify_progress(
        progress_cb,
        "MATCHING_AREAS",
        35,
        f"인증 영역을 확인하고 있습니다... ({extracted_pages}페이지 · {len(extracted_text):,}자)",
    )
    async with plan_database() as conn, conn.cursor(cursor=DictCursor) as cur:
        await lock_actor(conn, actor)
        year_row = await school_year(cur, year)
        year_id = int(year_row["year_id"])
        year_num = int(year_row["year"])
        await cur.execute(
            "SELECT area_id, grade, name FROM certification_areas WHERE year_id=%s ORDER BY display_order, area_id",
            (year_id,),
        )
        areas = list(await cur.fetchall())

    if not areas:
        warnings.append("대상 학년도에 등록된 인증 영역이 없어 영역 자동 매칭(matched_area_id)이 생략되었습니다.")

    unique_area_names = list(dict.fromkeys(str(a["name"]) for a in areas if a.get("name")))
    system_prompt, user_prompt = _build_prompts(extracted_text, year_num, grade, unique_area_names)
    timeout = min(MAX_AI_TIMEOUT_SECONDS, max(float(cfg.AI_TIMEOUT_SECONDS), MIN_AI_TIMEOUT_SECONDS))

    await _notify_progress(
        progress_cb,
        "CALLING_AI",
        60,
        "AI가 운영계획서를 분석해 세부 항목을 생성하고 있습니다...",
    )
    try:
        content = await _call_openai_criteria(
            api_key=cfg.OPENAI_API_KEY,
            model=model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            timeout=timeout,
        )
    except TimeoutError as exc:
        logger.warning("AI criteria PDF generation timed out (model=%s, timeout=%s)", model, timeout)
        raise AppException(
            ErrorCode.SERVICE_UNAVAILABLE,
            "AI 분석 시간이 초과되었습니다. 대상 학년을 지정하거나 PDF 분량을 줄여 다시 시도해 주세요.",
        ) from exc
    except httpx.HTTPStatusError as exc:
        status_code = exc.response.status_code
        detail = exc.response.text[:240]
        logger.warning("AI criteria PDF OpenAI HTTP %s (model=%s): %s", status_code, model, detail)
        if status_code in (401, 403):
            msg = "AI API 인증에 실패했습니다. API 키 설정을 확인하세요."
        elif status_code == 429:
            msg = "AI 요청 한도를 초과했습니다. 잠시 후 다시 시도해 주세요."
        elif status_code in (400, 404):
            msg = "AI 모델 호출이 거부되었습니다. 모델 설정을 확인하세요."
        else:
            msg = "AI 세부 기준 생성 호출에 실패했습니다."
        raise AppException(ErrorCode.SERVICE_UNAVAILABLE, msg) from exc
    except (httpx.HTTPError, AppException, ValueError, TypeError, KeyError, IndexError, OSError) as exc:
        logger.warning("AI criteria PDF generation failed (%s, model=%s)", type(exc).__name__, model)
        raise AppException(ErrorCode.SERVICE_UNAVAILABLE, "AI 세부 기준 생성 호출에 실패했습니다.") from exc

    await _notify_progress(progress_cb, "FINALIZING", 85, "생성된 항목과 배점 규칙을 검증·매칭하고 있습니다...")
    try:
        parsed_json = _extract_json_object(content)
    except (ValueError, TypeError) as exc:
        raise AppException(ErrorCode.VALIDATION_ERROR, "AI가 생성한 세부 내용 형식이 올바르지 않습니다.") from exc

    if not isinstance(parsed_json, dict):
        raise AppException(ErrorCode.VALIDATION_ERROR, "AI가 생성한 세부 내용 형식이 올바르지 않습니다.")

    raw_items = parsed_json.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise AppException(ErrorCode.VALIDATION_ERROR, "AI가 생성한 세부 내용 형식이 올바르지 않습니다.")

    raw_warnings = parsed_json.get("warnings")
    if isinstance(raw_warnings, list):
        for w in raw_warnings:
            if isinstance(w, str) and w.strip():
                warnings.append(w.strip())

    validated_items: list[GeneratedCriteriaItemDraft] = []
    for raw_item in raw_items:
        if not isinstance(raw_item, dict):
            raise AppException(ErrorCode.VALIDATION_ERROR, "AI가 생성한 세부 내용 형식이 올바르지 않습니다.")
        item_dict = dict(raw_item)
        if item_dict.get("target_grade") is None:
            item_dict["target_grade"] = grade if grade in (1, 2, 3) else 0
        if item_dict.get("rule_config") is None:
            item_dict["rule_config"] = {}
        if isinstance(item_dict.get("group_name"), str):
            item_dict["group_name"] = item_dict["group_name"].strip() or None
        effective_grade = grade if grade in (1, 2, 3) else item_dict.get("target_grade")
        if not isinstance(effective_grade, int) or isinstance(effective_grade, bool):
            effective_grade = 0
        area_name_val = str(item_dict.get("area_name") or "")
        matched_id = match_area_id(areas, area_name_val, effective_grade)
        item_dict["matched_area_id"] = matched_id
        if areas and matched_id is None and area_name_val:
            warnings.append(f"영역 '{area_name_val}'에 일치하는 대상 학년도 영역을 찾지 못했습니다.")
        try:
            validated_items.append(GeneratedCriteriaItemDraft.model_validate(item_dict))
        except Exception as exc:
            raise AppException(ErrorCode.VALIDATION_ERROR, "AI가 생성한 세부 내용 형식이 올바르지 않습니다.") from exc

    async with operation(
        actor,
        ip_address,
        "AI_CRITERIA_PDF_GENERATE",
        "ACADEMIC_YEAR",
        year_num,
        {"year": year_num, "model": model, "items_count": len(validated_items)},
    ):
        pass

    return GeneratedCriteriaDraft(
        year=year_num,
        model=model,
        extracted_pages=extracted_pages,
        items=validated_items,
        warnings=list(dict.fromkeys(warnings)),
    )


async def apply_criteria(
    actor: Any,
    ip_address: str | None,
    body: ApplyGeneratedCriteriaRequest,
) -> ApplyGeneratedCriteriaResponse:
    created_items: list[CreatedCriteriaItem] = []
    details: dict[str, Any] = {"year": body.year, "requested_count": len(body.items)}
    async with operation(actor, ip_address, "AI_CRITERIA_APPLY", "ACADEMIC_YEAR", body.year, details) as (_, cur):
        await cur.execute(
            "SELECT year_id, status FROM academic_years WHERE year=%s FOR UPDATE",
            (body.year,),
        )
        year_row = await cur.fetchone()
        if not year_row:
            raise AppException(ErrorCode.NOT_FOUND, "학년도를 찾을 수 없습니다.")
        if year_row["status"] == "CLOSED":
            raise AppException(ErrorCode.INACTIVE_YEAR)
        year_id = int(year_row["year_id"])

        await cur.execute(
            "SELECT area_id, grade, name, max_score FROM certification_areas WHERE year_id=%s FOR SHARE",
            (year_id,),
        )
        areas = {int(row["area_id"]): row for row in await cur.fetchall()}

        for item in body.items:
            area = areas.get(item.area_id)
            if not area:
                raise AppException(ErrorCode.VALIDATION_ERROR, "대상 학년도에 존재하지 않는 인증 영역입니다.")
            if area["grade"] not in (0, item.target_grade) or item.max_score > area["max_score"]:
                raise AppException(ErrorCode.VALIDATION_ERROR, "영역의 학년과 배점 상한을 확인하세요.")
            if item.scoring_type == 4 and not is_designated_hourly_item(area.get("name"), item.name):
                raise AppException(
                    ErrorCode.VALIDATION_ERROR,
                    "일반 세부 항목은 고정점수형 또는 구간/등급표 환산만 사용할 수 있습니다. 시간비례 누적은 봉사시간 항목에만 사용할 수 있습니다.",
                )

        group_cache: dict[tuple[int, str], int] = {}
        for item in body.items:
            group_id: int | None = None
            raw_gname = (item.group_name or "").strip()
            if raw_gname:
                gkey = (item.area_id, raw_gname)
                group_id = group_cache.get(gkey)
                if group_id is None:
                    await cur.execute(
                        "SELECT group_id FROM evaluation_item_groups WHERE area_id=%s AND name=%s LIMIT 1",
                        (item.area_id, raw_gname),
                    )
                    existing_group = await cur.fetchone()
                    if existing_group:
                        group_id = int(existing_group["group_id"])
                    else:
                        gcap = item.group_max_score if item.group_max_score is not None else item.max_score
                        await cur.execute(
                            """INSERT INTO evaluation_item_groups (area_id, name, max_score, aggregation_type)
                            VALUES (%s, %s, %s, 'SUM_CAP')""",
                            (item.area_id, raw_gname, gcap),
                        )
                        group_id = cur.lastrowid
                    group_cache[gkey] = group_id
            await cur.execute(
                """INSERT INTO evaluation_items
                (area_id,group_id,name,target_grade,max_score,scoring_type,requires_evidence,rule_config,is_active,is_temporary)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,FALSE)""",
                (
                    item.area_id,
                    group_id,
                    item.name,
                    item.target_grade,
                    item.max_score,
                    item.scoring_type,
                    item.requires_evidence,
                    json.dumps(item.rule_config, ensure_ascii=False) if item.rule_config is not None else None,
                    item.is_active,
                ),
            )
            created_items.append(CreatedCriteriaItem(item_id=cur.lastrowid, name=item.name))
        details["applied_count"] = len(created_items)

    return ApplyGeneratedCriteriaResponse(
        applied_count=len(created_items),
        created_items=created_items,
    )


def _job_key(job_id: str) -> str:
    return f"ai_pdf_job:{job_id}"


def _ws_ticket_key(ticket: str) -> str:
    return f"ai_pdf_ws_ticket:{ticket}"


def _job_cancel_key(job_id: str) -> str:
    return f"ai_pdf_job_cancel:{job_id}"


async def _write_pdf_job(redis: Any, job_id: str, payload: dict[str, Any]) -> None:
    await redis.setex(_job_key(job_id), JOB_TTL_SECONDS, json.dumps(payload, ensure_ascii=False))


async def get_pdf_job(redis: Any, job_id: str, actor_uuid: str) -> dict[str, Any] | None:
    raw = await redis.get(_job_key(job_id))
    if not raw:
        return None
    data = json.loads(raw)
    if data.get("actor_uuid") != actor_uuid:
        return None
    return data


async def issue_ws_ticket(redis: Any, job_id: str, actor_uuid: str) -> str | None:
    job = await get_pdf_job(redis, job_id, actor_uuid)
    if job is None:
        return None
    ws_ticket = token_urlsafe(24)
    await redis.setex(_ws_ticket_key(ws_ticket), WS_TICKET_TTL_SECONDS, actor_uuid)
    return ws_ticket


async def consume_ws_ticket(redis: Any, ticket: str) -> str | None:
    key = _ws_ticket_key(ticket)
    uid = await redis.get(key)
    if not uid:
        return None
    await redis.delete(key)
    return str(uid)


async def _notify_user_pdf_job(
    recipient_uuid: str,
    title: str,
    message: str,
    job_id: str,
) -> None:
    try:
        async with plan_database() as conn, conn.cursor() as cur:
            await cur.execute(
                """INSERT INTO notifications (recipient_uuid, category, title, message, target_type, target_id)
                VALUES (%s, 'AI_CRITERIA', %s, %s, 'ai_pdf_job', %s)""",
                (recipient_uuid, title, message, job_id),
            )
            await conn.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to record PDF job notification %s: %s", job_id, type(exc).__name__)


async def cancel_pdf_job(redis: Any, job_id: str, actor_uuid: str) -> dict[str, Any] | None:
    job = await get_pdf_job(redis, job_id, actor_uuid)
    if job is None:
        return None
    if job.get("stage") in ("COMPLETED", "FAILED", "CANCELLED"):
        return job
    await redis.setex(_job_cancel_key(job_id), JOB_TTL_SECONDS, "1")
    cancelled_payload = {
        "job_id": job_id,
        "actor_uuid": actor_uuid,
        "stage": "CANCELLED",
        "progress": 100,
        "message": "AI 분석이 중단되었습니다.",
    }
    await _write_pdf_job(redis, job_id, cancelled_payload)
    task = _ACTIVE_JOB_TASKS.get(job_id)
    if task is not None and not task.done():
        task.cancel()
    return cancelled_payload


async def _run_pdf_job(
    redis: Any,
    job_id: str,
    actor: Any,
    ip_address: str | None,
    *,
    file_bytes: bytes,
    filename: str | None,
    year: int | None,
    grade: int | None,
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
        draft = await generate_from_pdf(
            actor,
            ip_address,
            file_bytes=file_bytes,
            filename=filename,
            year=year,
            grade=grade,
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
                "message": "운영계획 PDF 기반 세부 기준 초안 생성이 완료되었습니다.",
                "result": draft.model_dump(mode="json"),
            },
        )
        await _notify_user_pdf_job(
            actor.uuid,
            "AI 세부 기준 초안 생성 완료",
            f"{draft.year}학년도 운영계획 PDF 분석이 완료되어 초안 {len(draft.items)}건을 생성했습니다.",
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
        await _notify_user_pdf_job(
            actor.uuid,
            "AI 세부 기준 초안 생성 실패",
            exc.message,
            job_id,
        )
    except Exception as exc:
        logger.exception("Unexpected failure in AI criteria PDF job %s: %s", job_id, type(exc).__name__)
        await _write_pdf_job(
            redis,
            job_id,
            {
                "job_id": job_id,
                "actor_uuid": actor.uuid,
                "stage": "FAILED",
                "progress": 100,
                "message": "AI 세부 기준 생성 호출에 실패했습니다.",
                "error": "AI 세부 기준 생성 호출에 실패했습니다.",
            },
        )
        await _notify_user_pdf_job(
            actor.uuid,
            "AI 세부 기준 초안 생성 실패",
            "AI 세부 기준 생성 호출에 실패했습니다.",
            job_id,
        )


async def start_pdf_job(
    redis: Any,
    actor: Any,
    ip_address: str | None,
    *,
    file_bytes: bytes,
    filename: str | None,
    year: int | None = None,
    grade: int | None = None,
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
            "message": "PDF 분석 작업을 준비하고 있습니다...",
        },
    )
    await redis.setex(_ws_ticket_key(ws_ticket), WS_TICKET_TTL_SECONDS, actor.uuid)
    task = asyncio.create_task(
        _run_pdf_job(
            redis,
            job_id,
            actor,
            ip_address,
            file_bytes=file_bytes,
            filename=filename,
            year=year,
            grade=grade,
        )
    )
    _BACKGROUND_TASKS.add(task)
    _ACTIVE_JOB_TASKS[job_id] = task

    def _cleanup(done_task: asyncio.Task[Any]) -> None:
        _BACKGROUND_TASKS.discard(done_task)
        _ACTIVE_JOB_TASKS.pop(job_id, None)

    task.add_done_callback(_cleanup)
    return {"job_id": job_id, "ws_ticket": ws_ticket, "status": "QUEUED"}
