"""External models receive only locally computed metrics and fixed topic codes."""

import asyncio
import json
import re

import httpx

from core.config import get_settings
from core.exceptions import AppException
from core.security import increment_counter_with_ttl
from core.security_utils import safe_http_request
from services.partd_dates import kst_today

DAILY_CALLS = 1000
USER_DAILY_CALLS = 30
FAILURES_PER_MINUTE = 5
COOLDOWN_SECONDS = 60
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
MAX_COMPLETION_TOKENS = 1024
MAX_RESPONSE_CHARS = 4000
UNSAFE_MARKDOWN_RE = re.compile(r"<\s*/?\s*[a-zA-Z!]|@|https?:|\]\(", re.IGNORECASE)

TOPICS = (
    "봉사",
    "외국어",
    "자격증",
    "대회",
    "인성",
    "직업기초",
    "전문기술",
    "인문",
    "졸업",
    "벌점",
    "증빙",
    "심사",
    "진로",
    "취업",
    "학습",
    "추천",
    "미달",
)


def topics(message):
    return [key for key in TOPICS if key in message]


async def reserve_call(redis, provider, uid):
    if await redis.get(f"ai:open:{provider}"):
        return False
    # The date changes at midnight in Korea. TTL is only for pruning old buckets.
    bucket = f"ai:requests:{kst_today()}"
    if await increment_counter_with_ttl(redis, f"{bucket}:{uid}", 86400) > USER_DAILY_CALLS:
        return False
    return await increment_counter_with_ttl(redis, bucket, 86400) <= DAILY_CALLS


async def generate(task, metrics, *, redis, uid):
    cfg = get_settings()
    provider = cfg.AI_PROVIDER
    model = (
        ((getattr(cfg, "OPENAI_MODEL", "") or "").strip() or (cfg.AI_MODEL or "").strip() or DEFAULT_OPENAI_MODEL)
        if provider == "openai"
        else (cfg.AI_MODEL or "").strip()
    )
    if provider not in ("gemini", "openai") or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", model):
        return None
    prompt = (
        "학교 인증제 상담·분석을 돕는 AI입니다. 아래 주제와 비식별 현황 요약에 근거해 핵심 조언과 실행 제안을 "
        "간결한 한국어 Markdown(글머리 기호 활용, 3~5줄 이내)으로 작성하세요. "
        "개인 이름, HTML 태그, URL, 이메일, @ 기호는 절대 포함하지 마세요. "
        + task
        + " "
        + json.dumps(metrics, ensure_ascii=False)
    )
    if provider == "gemini" and cfg.GEMINI_API_KEY:
        host = "generativelanguage.googleapis.com"
        url = f"https://{host}/v1beta/models/{model}:generateContent"
        headers = {"x-goog-api-key": cfg.GEMINI_API_KEY}
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"maxOutputTokens": MAX_COMPLETION_TOKENS},
        }
    elif provider == "openai" and cfg.OPENAI_API_KEY:
        host = "api.openai.com"
        url = f"https://{host}/v1/chat/completions"
        headers = {"Authorization": f"Bearer {cfg.OPENAI_API_KEY}"}
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "max_completion_tokens": MAX_COMPLETION_TOKENS,
        }
    else:
        return None
    if not await reserve_call(redis, provider, uid):
        return None
    timeout = max(0.1, min(25, cfg.AI_TIMEOUT_SECONDS))
    try:
        async with asyncio.timeout(timeout):
            response = await safe_http_request(
                "POST", url, headers=headers, json=payload, allowed_hosts=[host], timeout=timeout
            )
            response.raise_for_status()
            body = response.json()
            if provider == "gemini":
                text = body["candidates"][0]["content"]["parts"][0]["text"]
            else:
                text = body["choices"][0]["message"]["content"]
            if (
                not isinstance(text, str)
                or not text.strip()
                or len(text) > MAX_RESPONSE_CHARS
                or UNSAFE_MARKDOWN_RE.search(text)
            ):
                raise ValueError("Invalid model response")
            return "LLM_" + provider.upper(), text.strip()
    except (TimeoutError, httpx.HTTPError, AppException, ValueError, TypeError, KeyError, IndexError, OSError):
        if await increment_counter_with_ttl(redis, f"ai:failures:{provider}", 60) >= FAILURES_PER_MINUTE:
            await redis.setex(f"ai:open:{provider}", COOLDOWN_SECONDS, "1")
        return None


async def advise(data, key, task, metrics, *, redis, uid):
    data.update(analysis_source="RULE_FALLBACK", fallback_used=True)
    enriched_metrics = dict(metrics)
    if key in data and isinstance(data[key], str) and data[key].strip() and "현황요약" not in enriched_metrics:
        enriched_metrics["현황요약"] = data[key].strip()[:600]
    result = await generate(task, enriched_metrics, redis=redis, uid=uid)
    if result:
        source, suggestion = result
        data[key] += "\n\n" + suggestion
        data.update(analysis_source=source, fallback_used=False)
    return data


async def classify_with_llm(rows, message, fallback_data, *, redis, uid):
    """활성 후보 항목 중 학생 활동에 가장 적합한 1개 item_id를 OpenAI로 판별합니다."""
    cfg = get_settings()
    if cfg.AI_PROVIDER != "openai" or not (cfg.OPENAI_API_KEY or "").strip() or not rows:
        return {**fallback_data, "analysis_source": "RULE_FALLBACK", "fallback_used": True}
    model = (getattr(cfg, "OPENAI_MODEL", "") or "").strip() or (cfg.AI_MODEL or "").strip() or DEFAULT_OPENAI_MODEL
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", model):
        return {**fallback_data, "analysis_source": "RULE_FALLBACK", "fallback_used": True}
    if not await reserve_call(redis, "openai", uid):
        return {**fallback_data, "analysis_source": "RULE_FALLBACK", "fallback_used": True}

    catalog = [
        {"item_id": int(r["item_id"]), "area": r["area_name"], "item": r["item_name"]}
        for r in rows[:80]
    ]
    prompt = (
        "학교 마이스터 역량인증제 증빙 분류기입니다. 학생 활동 설명에 가장 알맞은 후보 항목 1개를 골라 "
        'JSON으로만 응답하세요: {"item_id": number|null, "confidence": 0.0~0.99, "reason": "한 줄 한국어 사유"}.\n'
        f"후보: {json.dumps(catalog, ensure_ascii=False)}\n"
        f"학생 입력: {message[:500]}"
    )
    host = "api.openai.com"
    url = f"https://{host}/v1/chat/completions"
    timeout = max(0.1, min(20.0, cfg.AI_TIMEOUT_SECONDS))
    try:
        async with asyncio.timeout(timeout):
            response = await safe_http_request(
                "POST",
                url,
                headers={"Authorization": f"Bearer {cfg.OPENAI_API_KEY}"},
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": prompt}],
                    "response_format": {"type": "json_object"},
                    "max_completion_tokens": 256,
                },
                allowed_hosts=[host],
                timeout=timeout,
            )
            response.raise_for_status()
            raw = response.json()["choices"][0]["message"]["content"]
            parsed = json.loads(raw)
            picked_id = parsed.get("item_id")
            matched = next((r for r in rows if int(r["item_id"]) == int(picked_id)), None) if picked_id is not None else None
            if not matched:
                return {**fallback_data, "analysis_source": "RULE_FALLBACK", "fallback_used": True}
            conf = max(0.1, min(0.99, round(float(parsed.get("confidence", 0.85)), 2)))
            reason = str(parsed.get("reason") or "AI가 활동 내용과 평가 항목을 매칭했습니다.").strip()[:300]
            if UNSAFE_MARKDOWN_RE.search(reason):
                reason = "AI가 활동 내용과 평가 항목을 매칭했습니다."
            return {
                "recommended_area_id": matched["area_id"],
                "recommended_area_name": matched["area_name"],
                "recommended_item_id": matched["item_id"],
                "recommended_item_name": matched["item_name"],
                "confidence": conf,
                "reason": reason,
                "analysis_source": "LLM_OPENAI",
                "fallback_used": False,
            }
    except (TimeoutError, httpx.HTTPError, AppException, ValueError, TypeError, KeyError, IndexError, OSError):
        if await increment_counter_with_ttl(redis, "ai:failures:openai", 60) >= FAILURES_PER_MINUTE:
            await redis.setex("ai:open:openai", COOLDOWN_SECONDS, "1")
        return {**fallback_data, "analysis_source": "RULE_FALLBACK", "fallback_used": True}
