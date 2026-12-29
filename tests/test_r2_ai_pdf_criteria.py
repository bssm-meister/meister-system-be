from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Self
from unittest.mock import AsyncMock

import httpx
import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from core import middleware
from core.config import load_settings
from core.database import get_db, get_redis
from core.exceptions import AppException, ErrorCode
from core.security import create_access_token
from main import app
from services import ai_criteria_generator, volunteer_db


def _build_pdf(text: str | None = "2026 Meister Operating Plan Volunteer 24pts") -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=595, height=842)
    if text:
        resources = DictionaryObject(
            {
                NameObject("/Font"): DictionaryObject(
                    {
                        NameObject("/F1"): DictionaryObject(
                            {
                                NameObject("/Type"): NameObject("/Font"),
                                NameObject("/Subtype"): NameObject("/Type1"),
                                NameObject("/BaseFont"): NameObject("/Helvetica"),
                            }
                        )
                    }
                )
            }
        )
        page[NameObject("/Resources")] = resources
        safe_text = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 72 720 Td ({safe_text}) Tj ET".encode("latin-1"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _auth_header(db_conn: Any, login_id: str = "admin01") -> dict[str, str]:
    user = next(u for u in db_conn.state.users if u["id"] == login_id)
    return {"Authorization": "Bearer " + create_access_token(user["uuid"])}


class _CriteriaDB:
    def __init__(self, base_conn: Any) -> None:
        self._base = base_conn
        self.state = base_conn.state
        self.areas: list[dict[str, Any]] = [
            {"area_id": 1, "year_id": 1, "grade": 0, "name": "직업기초능력", "max_score": 40},
            {"area_id": 2, "year_id": 1, "grade": 0, "name": "전문기술역량", "max_score": 120},
            {"area_id": 3, "year_id": 1, "grade": 0, "name": "인성/직업의식", "max_score": 80},
            {"area_id": 4, "year_id": 1, "grade": 1, "name": "외국어 능력", "max_score": 80},
            {"area_id": 5, "year_id": 1, "grade": 0, "name": "외국어 능력", "max_score": 80},
        ]
        self.items: list[dict[str, Any]] = []

    def cursor(self, *args: Any, **kwargs: Any) -> _CriteriaCursor:
        return _CriteriaCursor(self, self._base.cursor(*args, **kwargs))

    async def autocommit(self, enabled: bool) -> None:
        await self._base.autocommit(enabled)

    async def commit(self) -> None:
        await self._base.commit()

    async def rollback(self) -> None:
        await self._base.rollback()


class _CriteriaCursor:
    def __init__(self, conn: _CriteriaDB, base_cur: Any) -> None:
        self._conn = conn
        self._base = base_cur
        self._results: list[dict[str, Any]] = []
        self.lastrowid = 0
        self.rowcount = 0

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        norm = " ".join(sql.split()).upper()
        self._results = []
        self.rowcount = 0

        if "SELECT UUID, ROLE, MUST_CHANGE_PASSWORD, IS_DELETED FROM USERS WHERE UUID = %S" in norm:
            u_uuid = params[0]
            self._results = [
                {
                    "uuid": u["uuid"],
                    "role": u["role"],
                    "must_change_password": u["must_change_password"],
                    "is_deleted": u["is_deleted"],
                }
                for u in self._conn.state.users
                if u["uuid"] == u_uuid
            ][:1]
            return

        if "FROM ACADEMIC_YEARS" in norm:
            if "STATUS='ACTIVE'" in norm:
                self._results = [
                    {"year_id": y["year_id"], "year": y["year"], "status": y["status"]}
                    for y in self._conn.state.academic_years
                    if y["status"] == "ACTIVE"
                ][:1]
            elif params:
                self._results = [
                    {"year_id": y["year_id"], "year": y["year"], "status": y["status"]}
                    for y in self._conn.state.academic_years
                    if y["year"] == params[0]
                ][:1]
            return

        if "SELECT YEAR_ID, STATUS FROM ACADEMIC_YEARS WHERE YEAR=%S" in norm:
            self._results = [
                {"year_id": y["year_id"], "status": y["status"]}
                for y in self._conn.state.academic_years
                if y["year"] == params[0]
            ][:1]
            return

        if "FROM CERTIFICATION_AREAS WHERE YEAR_ID=%S" in norm:
            self._results = [dict(a) for a in self._conn.areas if a["year_id"] == params[0]]
            return

        if norm.startswith("INSERT INTO EVALUATION_ITEMS"):
            new_id = len(self._conn.items) + 1
            self._conn.items.append(
                {
                    "item_id": new_id,
                    "area_id": params[0],
                    "name": params[1],
                    "target_grade": params[2],
                    "max_score": params[3],
                    "scoring_type": params[4],
                    "requires_evidence": params[5],
                    "rule_config": params[6],
                    "is_active": params[7],
                }
            )
            self.lastrowid = new_id
            self.rowcount = 1
            return

        await self._base.execute(sql, params)
        self._results = await self._base.fetchall()
        self.lastrowid = self._base.lastrowid
        self.rowcount = self._base.rowcount

    async def fetchone(self) -> dict[str, Any] | None:
        return self._results[0] if self._results else None

    async def fetchall(self) -> list[dict[str, Any]]:
        return list(self._results)


def test_openai_model_config_and_env_templates() -> None:
    cfg_default = load_settings({})
    assert cfg_default.OPENAI_MODEL == "gpt-6.1-sol"
    cfg_override = load_settings({"OPENAI_MODEL": "gpt-6.1-pro"})
    assert cfg_override.OPENAI_MODEL == "gpt-6.1-pro"

    be_env = Path(__file__).resolve().parents[1] / ".env.example"
    prod_env = Path(__file__).resolve().parents[2] / ".env.prod.example"
    assert "OPENAI_MODEL=gpt-6.1-sol" in be_env.read_text(encoding="utf-8")
    if prod_env.exists():
        assert "OPENAI_MODEL=gpt-6.1-" in prod_env.read_text(encoding="utf-8")


def test_middleware_body_limit_for_ai_pdf_upload() -> None:
    path = "/api/v2/ai/criteria/generate-from-pdf"
    limit = middleware._resolve_body_limit("POST", path)
    assert limit >= 10 * 1024 * 1024
    assert limit == 12 * 1024 * 1024
    assert middleware._resolve_body_limit("POST", "/api/v2/ai/criteria/apply") == middleware.DEFAULT_MAX_BODY_BYTES


async def test_generate_from_pdf_success_and_area_matching(monkeypatch, db_conn, redis_wrapper) -> None:
    criteria_db = _CriteriaDB(db_conn)

    async def session():
        yield criteria_db

    monkeypatch.setattr(volunteer_db, "get_db", session)
    monkeypatch.setitem(app.dependency_overrides, get_db, session)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)

    cfg = SimpleNamespace(OPENAI_API_KEY="sk-test", OPENAI_MODEL="gpt-6.1-sol", AI_MODEL="", AI_TIMEOUT_SECONDS=15.0)
    monkeypatch.setattr(ai_criteria_generator, "get_settings", lambda: cfg)

    captured: dict[str, Any] = {}

    async def fake_request(method: str, url: str, **kwargs: Any) -> httpx.Response:
        captured["method"] = method
        captured["url"] = url
        captured["allowed_hosts"] = kwargs.get("allowed_hosts")
        captured["timeout"] = kwargs.get("timeout")
        captured["model"] = kwargs["json"]["model"]
        content = json.dumps(
            {
                "items": [
                    {
                        "area_name": "① 직업기초능력 (40점, 10%)",
                        "name": "NCS 직업기초능력평가",
                        "target_grade": 0,
                        "max_score": 20,
                        "scoring_type": 3,
                        "requires_evidence": True,
                        "rule_config": {
                            "type": "LOOKUP_TABLE",
                            "table": [{"label": "우수", "min": 80, "max": 100, "score": 20}],
                        },
                    },
                    {
                        "area_name": "③ 인성·직업의식",
                        "name": "교내외 봉사활동",
                        "target_grade": 0,
                        "max_score": 24,
                        "scoring_type": 4,
                        "requires_evidence": False,
                        "rule_config": {"type": "HOURLY_ACCUMULATED", "unit_score": 0.3, "max_score": 24},
                    },
                    {
                        "area_name": "⑤ 외국어 능력",
                        "name": "TOEIC 응시",
                        "target_grade": 1,
                        "max_score": 30,
                        "scoring_type": 1,
                        "requires_evidence": True,
                        "rule_config": {"type": "FIXED", "score": 30},
                    },
                ],
                "warnings": [],
            },
            ensure_ascii=False,
        )
        return httpx.Response(
            200,
            request=httpx.Request(method, url),
            json={"choices": [{"message": {"content": content}}]},
        )

    monkeypatch.setattr(ai_criteria_generator, "safe_http_request", fake_request)

    pdf_bytes = _build_pdf("2026 Meister Operating Plan NCS TOEIC Volunteer 0.3 per hour max 80h 24pt")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/api/v2/ai/criteria/generate-from-pdf",
            headers=_auth_header(db_conn, "homeroom21"),
            files={"file": ("plan.pdf", pdf_bytes, "application/pdf")},
            data={"year": "2026"},
        )
    assert resp.status_code == 200, resp.text
    payload = resp.json()["data"]
    assert payload["model"] == "gpt-6.1-sol"
    assert payload["extracted_pages"] == 1
    assert len(payload["items"]) == 3
    assert payload["items"][0]["matched_area_id"] == 1
    assert payload["items"][1]["matched_area_id"] == 3
    assert payload["items"][1]["scoring_type"] == 4
    assert payload["items"][2]["matched_area_id"] == 4  # prefers grade=1 area over grade=0
    assert captured["allowed_hosts"] == ["api.openai.com"]
    assert captured["timeout"] >= 60.0
    assert captured["model"] == "gpt-6.1-sol"


async def test_generate_from_pdf_error_cases_and_rbac(monkeypatch, db_conn, redis_wrapper) -> None:
    criteria_db = _CriteriaDB(db_conn)

    async def session():
        yield criteria_db

    monkeypatch.setattr(volunteer_db, "get_db", session)
    monkeypatch.setitem(app.dependency_overrides, get_db, session)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)

    pdf_bytes = _build_pdf("2026 Operating Plan")
    empty_pdf = _build_pdf(None)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1) Unauthenticated rejected before reading multipart
        unauth = await client.post(
            "/api/v2/ai/criteria/generate-from-pdf",
            files={"file": ("plan.pdf", pdf_bytes, "application/pdf")},
        )
        assert unauth.status_code == 401

        # 2) Student role forbidden
        stu = await client.post(
            "/api/v2/ai/criteria/generate-from-pdf",
            headers=_auth_header(db_conn, "student21"),
            files={"file": ("plan.pdf", pdf_bytes, "application/pdf")},
        )
        assert stu.status_code == 403

        # 3) Non-PDF / fake PDF magic bytes / empty text PDF
        bad_ext = await client.post(
            "/api/v2/ai/criteria/generate-from-pdf",
            headers=_auth_header(db_conn, "admin01"),
            files={"file": ("plan.txt", b"hello", "text/plain")},
        )
        assert bad_ext.status_code == 400 and bad_ext.json()["code"] == "INVALID_FILE_TYPE"

        fake_pdf = await client.post(
            "/api/v2/ai/criteria/generate-from-pdf",
            headers=_auth_header(db_conn, "admin01"),
            files={"file": ("plan.pdf", b"NOT-A-PDF", "application/pdf")},
        )
        assert fake_pdf.status_code == 400 and fake_pdf.json()["code"] == "INVALID_FILE_TYPE"

        blank_pdf = await client.post(
            "/api/v2/ai/criteria/generate-from-pdf",
            headers=_auth_header(db_conn, "admin01"),
            files={"file": ("blank.pdf", empty_pdf, "application/pdf")},
        )
        assert blank_pdf.status_code == 400 and blank_pdf.json()["code"] == "VALIDATION_ERROR"

        # 4) Missing OPENAI_API_KEY -> 503 SERVICE_UNAVAILABLE
        monkeypatch.setattr(
            ai_criteria_generator,
            "get_settings",
            lambda: SimpleNamespace(OPENAI_API_KEY="", OPENAI_MODEL="gpt-6.1-sol", AI_MODEL="", AI_TIMEOUT_SECONDS=30.0),
        )
        no_key = await client.post(
            "/api/v2/ai/criteria/generate-from-pdf",
            headers=_auth_header(db_conn, "admin01"),
            files={"file": ("plan.pdf", pdf_bytes, "application/pdf")},
        )
        assert no_key.status_code == 503 and no_key.json()["code"] == "SERVICE_UNAVAILABLE"

        # 5) External API failure / timeout -> 503 SERVICE_UNAVAILABLE
        monkeypatch.setattr(
            ai_criteria_generator,
            "get_settings",
            lambda: SimpleNamespace(OPENAI_API_KEY="sk-test", OPENAI_MODEL="gpt-6.1-sol", AI_MODEL="", AI_TIMEOUT_SECONDS=30.0),
        )
        monkeypatch.setattr(ai_criteria_generator, "safe_http_request", AsyncMock(side_effect=TimeoutError))
        timeout_res = await client.post(
            "/api/v2/ai/criteria/generate-from-pdf",
            headers=_auth_header(db_conn, "admin01"),
            files={"file": ("plan.pdf", pdf_bytes, "application/pdf")},
        )
        assert timeout_res.status_code == 503 and timeout_res.json()["code"] == "SERVICE_UNAVAILABLE"

        # 6) Invalid JSON / disallowed scoring_type=4 on non-volunteer item -> 400 VALIDATION_ERROR
        for bad_content in (
            "not-valid-json",
            json.dumps({"items": []}),
            json.dumps(
                {
                    "items": [
                        {
                            "area_name": "전문기술역량",
                            "name": "정보처리기능사",
                            "target_grade": 0,
                            "max_score": 20,
                            "scoring_type": 4,
                            "requires_evidence": True,
                            "rule_config": {"type": "HOURLY_ACCUMULATED", "unit_score": 1},
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "items": [
                        {
                            "area_name": "전문기술역량",
                            "name": "자격증",
                            "target_grade": 0,
                            "max_score": 20,
                            "scoring_type": 2,
                            "requires_evidence": True,
                            "rule_config": {"type": "TIERED_DECAY"},
                        }
                    ]
                }
            ),
        ):
            async def bad_resp(method: str, url: str, _c: str = bad_content, **kwargs: Any) -> httpx.Response:
                return httpx.Response(
                    200,
                    request=httpx.Request(method, url),
                    json={"choices": [{"message": {"content": _c}}]},
                )

            monkeypatch.setattr(ai_criteria_generator, "safe_http_request", bad_resp)
            bad_res = await client.post(
                "/api/v2/ai/criteria/generate-from-pdf",
                headers=_auth_header(db_conn, "admin01"),
                files={"file": ("plan.pdf", pdf_bytes, "application/pdf")},
            )
            assert bad_res.status_code == 400 and bad_res.json()["code"] == "VALIDATION_ERROR"


async def test_apply_generated_criteria_admin_only_and_audit(monkeypatch, db_conn, redis_wrapper) -> None:
    criteria_db = _CriteriaDB(db_conn)

    async def session():
        yield criteria_db

    monkeypatch.setattr(volunteer_db, "get_db", session)
    monkeypatch.setitem(app.dependency_overrides, get_db, session)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)

    body = {
        "year": 2026,
        "items": [
            {
                "area_id": 1,
                "area_name": "직업기초능력",
                "name": "NCS 평가",
                "target_grade": 0,
                "max_score": 20,
                "scoring_type": 1,
                "requires_evidence": True,
                "rule_config": {"type": "FIXED", "score": 20},
                "is_active": True,
            },
            {
                "area_id": 3,
                "area_name": "인성/직업의식",
                "name": "봉사시간 연계",
                "target_grade": 0,
                "max_score": 24,
                "scoring_type": 4,
                "requires_evidence": False,
                "rule_config": {"type": "HOURLY_ACCUMULATED", "unit_score": 0.3, "max_score": 24},
                "is_active": True,
            },
        ],
    }

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Teacher cannot apply criteria (admin only)
        forbidden = await client.post(
            "/api/v2/ai/criteria/apply",
            headers=_auth_header(db_conn, "homeroom21"),
            json=body,
        )
        assert forbidden.status_code == 403

        # Disallowed scoring_type=4 on non-volunteer item rejected even if area_name omitted
        invalid = await client.post(
            "/api/v2/ai/criteria/apply",
            headers=_auth_header(db_conn, "admin01"),
            json={
                "year": 2026,
                "items": [
                    {
                        "area_id": 2,
                        "name": "해커톤 수상",
                        "target_grade": 0,
                        "max_score": 20,
                        "scoring_type": 4,
                        "requires_evidence": True,
                        "rule_config": {"type": "HOURLY_ACCUMULATED", "unit_score": 1},
                    }
                ],
            },
        )
        assert invalid.status_code == 400 and invalid.json()["code"] == "VALIDATION_ERROR"

        # Valid apply
        ok = await client.post(
            "/api/v2/ai/criteria/apply",
            headers=_auth_header(db_conn, "admin01"),
            json=body,
        )
        assert ok.status_code == 200, ok.text
        data = ok.json()["data"]
        assert data["applied_count"] == 2
        assert len(criteria_db.items) == 2
        assert any(log["action_type"] == "AI_CRITERIA_APPLY" for log in db_conn.state.system_audit_logs)


def test_extract_pdf_text_rejects_oversized_or_too_many_pages(monkeypatch) -> None:
    with pytest.raises(AppException) as e_size:
        ai_criteria_generator.extract_pdf_text(b"%PDF-1.4\n" + b"a" * (ai_criteria_generator.MAX_PDF_BYTES + 1))
    assert e_size.value.error_code == ErrorCode.FILE_TOO_LARGE

    writer = PdfWriter()
    for _ in range(51):
        writer.add_blank_page(width=100, height=100)
    buf = BytesIO()
    writer.write(buf)
    with pytest.raises(AppException) as e_pages:
        ai_criteria_generator.extract_pdf_text(buf.getvalue())
    assert e_pages.value.error_code == ErrorCode.VALIDATION_ERROR
