from __future__ import annotations

import logging
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

import httpx
from asyncmy.errors import IntegrityError
from pydantic import Field, ValidationError, field_validator
from starlette.concurrency import run_in_threadpool

from core.config import get_settings
from core.exceptions import AppException, ErrorCode
from schemas.common import StrictBaseModel
from schemas.years import Year
from services.ai_criteria_generator import (
    MAX_AI_TIMEOUT_SECONDS,
    MIN_AI_TIMEOUT_SECONDS,
    _call_openai_criteria,
    _extract_json_object,
    extract_pdf_text,
)
from services.operations import operation, school_year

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
        "- 점수 범위 표기(예: 1~2점, 1~5점, 3~5점)는 대표 기본점수(최소 또는 최대)를 points에 넣고 description에 범위를 적으세요.\n"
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
) -> GeneratedMeritRulesDraft:
    extracted_pages, extracted_text, warnings = await run_in_threadpool(extract_pdf_text, pdf_bytes)
    settings = get_settings()
    if settings.AI_PROVIDER != "openai" or not settings.OPENAI_API_KEY.get_secret_value().strip():
        raise AppException(ErrorCode.SERVICE_UNAVAILABLE, "AI 기능이 비활성화되어 있습니다.")

    async with operation(actor, ip_address, "AI_MERIT_RULES_PDF_READ", "ACADEMIC_YEAR", year or 0, {"year": year}) as (
        _,
        cur,
    ):
        year_row = await school_year(cur, year)
        year_num = int(year_row["year"])

    model = (getattr(settings, "OPENAI_CRITERIA_MODEL", "") or settings.OPENAI_MODEL).strip() or settings.OPENAI_MODEL
    timeout = min(max(float(getattr(settings, "OPENAI_TIMEOUT_SECONDS", 60.0)), MIN_AI_TIMEOUT_SECONDS), MAX_AI_TIMEOUT_SECONDS)
    api_key = settings.OPENAI_API_KEY.get_secret_value().strip()
    system_prompt, user_prompt = _build_merit_prompts(year_num, extracted_text)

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
