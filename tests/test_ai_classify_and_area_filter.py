"""증빙 제출 직업기초능력 제외 및 AI 자동 추천(LLM + 동의어 폴백) 회귀 테스트."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from services import advice, advice_provider


def _sample_rows():
    return [
        {"area_id": 2, "area_name": "전문기술역량", "item_id": 21, "item_name": "SW관련대회", "max_score": 50},
        {"area_id": 2, "area_name": "전문기술역량", "item_id": 22, "item_name": "전공관련자격증", "max_score": 30},
        {"area_id": 5, "area_name": "외국어능력", "item_id": 51, "item_name": "외국어공인인증", "max_score": 30},
        {"area_id": 4, "area_name": "인문학적소양", "item_id": 41, "item_name": "인문분야자격증", "max_score": 20},
    ]


def test_classify_matches_domain_synonyms():
    rows = _sample_rows()
    assert advice.classify(rows, "토익 850점 취득")["recommended_item_id"] == 51
    assert advice.classify(rows, "정보올림피아드 은상")["recommended_item_id"] == 21
    assert advice.classify(rows, "정보처리기능사 합격")["recommended_item_id"] == 22
    assert advice.classify(rows, "한국사능력검정시험 1급")["recommended_item_id"] == 41


@pytest.mark.asyncio
async def test_candidates_excludes_basic_vocational_and_volunteer_for_student():
    executed = []

    class FakeCur:
        async def execute(self, sql, params):
            executed.append((sql, params))

        async def fetchall(self):
            return []

    await advice.candidates(FakeCur(), 3, 2, for_student_submission=True)
    sql = executed[0][0]
    assert "직업기초능력" in sql
    assert "scoring_type <> 4" in sql


@pytest.mark.asyncio
async def test_classify_with_llm_uses_openai_result_and_falls_back():
    rows = _sample_rows()
    fallback = advice.classify(rows, "토익 850점")
    fake_cfg = SimpleNamespace(
        AI_PROVIDER="openai",
        OPENAI_API_KEY="sk-test",
        OPENAI_MODEL="gpt-6.1-sol",
        AI_MODEL="",
        AI_TIMEOUT_SECONDS=10.0,
    )

    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"item_id": 51, "confidence": 0.94, "reason": "공인어학 성적 제출입니다."}
                            )
                        }
                    }
                ]
            }

    redis = AsyncMock()
    redis.get.return_value = None
    with (
        patch.object(advice_provider, "get_settings", return_value=fake_cfg),
        patch.object(advice_provider, "reserve_call", AsyncMock(return_value=True)),
        patch.object(advice_provider, "safe_http_request", AsyncMock(return_value=FakeResp())),
    ):
        res = await advice_provider.classify_with_llm(rows, "토익 850점", fallback, redis=redis, uid="u1")
    assert res["recommended_item_id"] == 51
    assert res["analysis_source"] == "LLM_OPENAI"
    assert res["fallback_used"] is False

    # API 실패 시 개선된 동의어 fallback 반환
    with (
        patch.object(advice_provider, "get_settings", return_value=fake_cfg),
        patch.object(advice_provider, "reserve_call", AsyncMock(return_value=True)),
        patch.object(advice_provider, "safe_http_request", AsyncMock(side_effect=TimeoutError())),
        patch.object(advice_provider, "increment_counter_with_ttl", AsyncMock(return_value=1)),
    ):
        fb = await advice_provider.classify_with_llm(rows, "토익 850점", fallback, redis=redis, uid="u1")
    assert fb["recommended_item_id"] == 51
    assert fb["fallback_used"] is True


@pytest.mark.asyncio
async def test_generate_uses_openai_model_and_student_reply_handles_recommend():
    captured = {}

    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": "- 외국어 영역 보완을 권장합니다."}}]}

    async def fake_http(method, url, headers=None, json=None, allowed_hosts=None, timeout=None):
        captured["model"] = json["model"]
        return FakeResp()

    fake_cfg = SimpleNamespace(
        AI_PROVIDER="openai",
        OPENAI_API_KEY="sk-test",
        OPENAI_MODEL="gpt-6.1-sol",
        AI_MODEL="",
        AI_TIMEOUT_SECONDS=10.0,
    )
    redis = AsyncMock()
    redis.get.return_value = None
    with (
        patch.object(advice_provider, "get_settings", return_value=fake_cfg),
        patch.object(advice_provider, "reserve_call", AsyncMock(return_value=True)),
        patch.object(advice_provider, "safe_http_request", side_effect=fake_http),
    ):
        res = await advice_provider.generate("학생 인증 상담", {"주제": ["추천"]}, redis=redis, uid="u1")
    assert res is not None and res[0] == "LLM_OPENAI"
    assert captured["model"] == "gpt-6.1-sol"

    reply = advice.student_reply(
        {
            "total_score": 120.0,
            "cert_status": "보완 필요",
            "demerit_total": 0.0,
            "unmet_areas": ["외국어능력"],
            "areas": [{"name": "외국어능력", "score": 0.0, "grade": "미달성"}],
            "pending_count": 0,
        },
        10.0,
        ["추천"],
    )
    assert "120.0점" in reply
    assert "외국어능력" in reply
    assert "미달 영역 추천 활동 보기" in reply
