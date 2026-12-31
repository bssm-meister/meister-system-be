import re
from io import BytesIO
from secrets import token_urlsafe
from unittest.mock import AsyncMock, MagicMock
from zipfile import ZipFile

import httpx
import pytest
from asyncmy.errors import IntegrityError
from openpyxl import Workbook
from pydantic import ValidationError
from starlette.formparsers import MultiPartException
from starlette.requests import Request
from starlette.routing import Match

from core import middleware
from core.database import get_db, get_redis
from core.exceptions import AppException
from core.security import create_access_token
from main import app
from routers import promotions as routes
from schemas.promotions import Prepare, Reassign, Review
from services import promotion_db, promotion_roster
from services.promotion_roster import classify, parse_roster
from services.promotion_snapshot import certification_grade
from services.promotions import reviewed_change


def workbook(*rows):
    book = Workbook()
    book.active.append(["이름", "학번", "학년", "반", "번호"])
    for row in rows:
        book.active.append(row)
    data = BytesIO()
    book.save(data)
    return data.getvalue()


def test_uid_matching_and_progression():
    roster = parse_roster(workbook(["홍길동", "1101", 2, 1, 5], ["김영희", 10102, 2, 1, 3]))
    assert set(roster) == {(1, 1, 1), (1, 1, 2)}
    assert classify(1, 2) == "PROMOTE"
    assert classify(1, 1) == "RETAIN"
    assert classify(3, None) == "GRADUATE"
    assert classify(None, 2) == "TRANSFER_IN"
    assert classify(1, None) == "TRANSFER_OUT"
    assert classify(1, 3) == "UNMATCHED"


@pytest.mark.security
@pytest.mark.parametrize(
    "row",
    [
        ["홍길동", "1101", 1, 1, 2],
        ["김영희", "1102", 2, 1, 5],
        ["=1+1", "1103", 2, 2, 1],
        ["박민수", "1104", 4, 1, 1],
        ["이서연", "1105", 1, 1, True],
    ],
)
def test_invalid_roster(row):
    with pytest.raises(AppException):
        parse_roster(workbook(["홍길동", "1101", 2, 1, 5], row))


@pytest.mark.security
def test_invalid_review_and_mapping():
    with pytest.raises(ValidationError):
        Prepare(source_year=2026, target_year=2028)
    with pytest.raises(ValidationError):
        Review(roster_token="t", enrollment_status="LEAVE", role="admin")
    with pytest.raises(ValidationError):
        Reassign(target_year=2027, mappings=[{"teacher_id": 1, "position": "정담임"}])
    with pytest.raises(ValidationError):
        Reassign(target_year=2027, mappings=[{"teacher_id": 1, "position": "일반교사"}] * 2)
    with pytest.raises(ValidationError):
        Reassign(
            target_year=2027,
            mappings=[
                {
                    "teacher_id": 1,
                    "grade": 2,
                    "class_num": 1,
                    "position": "정담임",
                    "delegated_permissions": ["BATCH_CONFIRM"],
                }
            ],
        )
    with pytest.raises(AppException):
        reviewed_change({"prev_grade": 1, "next_grade": None}, "GRADUATED")
    with pytest.raises(AppException):
        reviewed_change({"prev_grade": 1, "next_grade": None}, "ENROLLED")


@pytest.mark.security
@pytest.mark.parametrize("login", ["student21", "homeroom21"])
async def test_admin_routes(monkeypatch, db_conn, redis_wrapper, login):
    async def session():
        yield db_conn

    monkeypatch.setattr(routes, "get_db", session)
    monkeypatch.setitem(app.dependency_overrides, get_db, session)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)
    paths = {k: v for k, v in app.openapi()["paths"].items() if k.startswith("/api/v2/admin/promotions/")}
    assert len(paths) == 9
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for path, operations in paths.items():
            response = await client.request(
                next(iter(operations)), path.replace("{student_id}", "1"), headers=headers(db_conn, login)
            )
            assert response.status_code == 403


UPLOAD = "/api/v2/admin/promotions/assignments/upload"


def headers(conn, login="admin01"):
    user = next(u for u in conn.state.users if u["id"] == login)
    return {"Authorization": "Bearer " + create_access_token(user["uuid"])}


@pytest.mark.security
async def test_unauthorized_before_body_or_session(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("인증 전 DB 또는 multipart 접근")

    monkeypatch.setattr(routes, "get_db", forbidden)
    monkeypatch.setattr(Request, "form", forbidden)
    monkeypatch.setitem(app.dependency_overrides, get_db, forbidden)
    monkeypatch.setitem(app.dependency_overrides, get_redis, forbidden)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for auth in ({}, {"Authorization": "Bearer invalid"}):
            response = await client.post(UPLOAD, files={"file": ("test.xlsx", b"test")}, headers=auth)
            assert response.status_code == 401
        response = await client.post(UPLOAD, headers={"Content-Length": str(51 * 1024 * 1024 + 1)})
        assert response.status_code == 413
        response = await client.post("/api/v2/admin/promotions/preview", headers={"Content-Length": str(2097153)})
        assert response.status_code == 413


@pytest.mark.security
async def test_upload_sessions_and_limits(monkeypatch, db_conn, redis_wrapper):
    events = []

    async def session():
        events.append("acquire")
        try:
            yield db_conn
        finally:
            events.append("release")

    original = Request.form

    def form(self, **kwargs):
        events.append("form")
        return original(self, **kwargs)

    def parse(data):
        events.append("parse")
        assert len(data) > 2 * 1024 * 1024
        return parse_roster(data)

    async def upload(conn, actor, year, roster, ip):
        events.append("write")
        assert conn is db_conn and actor.role == "admin" and year == 2027
        assert roster[(1, 1, 1)].grade == 2
        return routes.Uploaded(roster_token=token_urlsafe(), parsed_students_count=1)

    monkeypatch.setattr(Request, "form", form)
    monkeypatch.setattr(routes, "parse_roster", parse)
    monkeypatch.setattr(routes.promotions, "upload", upload)
    monkeypatch.setattr(routes, "get_db", session)
    monkeypatch.setitem(app.dependency_overrides, get_db, session)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        padded = BytesIO(workbook(["홍길동", "1101", 2, 1, 5]))
        with ZipFile(padded, "a") as archive:
            archive.writestr("xl/media/padding.bin", bytes(2097153))
        payload = {"files": {"file": ("test.xlsx", padded.getvalue())}, "data": {"target_year": "2027"}}
        response = await client.post(UPLOAD, headers=headers(db_conn, "student21"), **payload)
        assert response.status_code == 403 and events == ["acquire", "release"]
        events.clear()
        payload["data"]["metadata"] = "x" * 256
        response = await client.post(UPLOAD, headers=headers(db_conn), **payload)
        assert response.status_code == 200, response.text
        assert events == ["acquire", "release", "form", "parse", "acquire", "write", "release"]
        for sid in ("0", "-1", "2147483648"):
            response = await client.patch(
                f"/api/v2/admin/promotions/students/{sid}/status",
                headers=headers(db_conn),
                json={"roster_token": "test", "enrollment_status": "ENROLLED"},
            )
            assert response.status_code == 400

        events.clear()
        invalid = await client.post(UPLOAD, headers=headers(db_conn), data={"target_year": "2027"})
        assert invalid.status_code == 400 and "form" not in events
        with monkeypatch.context() as patch:
            patch.setattr(routes, "MAX_ROSTER_BYTES", 1024)
            oversized = await client.post(UPLOAD, headers=headers(db_conn), **payload)
            assert oversized.json()["code"] == "FILE_TOO_LARGE" and "parse" not in events

            async def chunks():
                yield b'--boundary\r\nContent-Disposition: form-data; name="file"; filename="x.xlsx"\r\n\r\n'
                yield bytes(1025)

            patch.setattr(middleware, "UPLOAD_MAX_BODY_BYTES", 1024)
            auth = {**headers(db_conn), "Content-Type": "multipart/form-data; boundary=boundary"}
            streamed = await client.post(UPLOAD, headers=auth, content=chunks())
            assert streamed.status_code == 413 and "parse" not in events

        # A role revoked during parsing must prevent the write under the new session.
        def revoke(data):
            next(u for u in db_conn.state.users if u["id"] == "admin01")["role"] = 1
            return {}

        monkeypatch.setattr(routes, "parse_roster", revoke)
        events.clear()
        response = await client.post(UPLOAD, headers=headers(db_conn), **payload)
        assert response.status_code == 403
        assert "write" not in events


@pytest.mark.security
async def test_duplicate_and_failed_rollback():
    conn = MagicMock()
    conn.autocommit = AsyncMock()
    conn.rollback = AsyncMock(side_effect=RuntimeError("rollback failed"))
    with pytest.raises(AppException) as error:
        async with promotion_db.transaction(conn, None, "PROMOTION_CONFIRM", 2027, None, {}):
            raise IntegrityError(1062, "duplicate")
    assert error.value.status_code == 409
    conn.close.assert_called_once()
    conn.autocommit.assert_awaited_once_with(False)


def test_grade_uses_lowest_area_only_if_eligible():
    result = {"graduationCertEligible": True, "areas": [{"grade": "S"}] * 5}
    assert certification_grade(result) == "S"
    for grade in ("A", "B"):
        result["areas"][0] = {"grade": grade}
        assert certification_grade(result) == grade
    result["graduationCertEligible"] = False
    assert certification_grade(result) == "미달성"


@pytest.mark.security
def test_roster_integral_floats_and_timeout(monkeypatch):
    # openpyxl normally serializes 2.0 as 2. Force an Excel numeric cell with a decimal point.
    output = BytesIO()
    with ZipFile(BytesIO(workbook(["홍길동", 1112, 2, 1, 5]))) as source, ZipFile(output, "w") as dest:
        for name in source.namelist():
            data = source.read(name)
            if name.endswith("sheet1.xml"):
                data = data.replace(b"</v>", b".0</v>")
            dest.writestr(name, data)
    assert parse_roster(output.getvalue())[(1, 1, 12)].grade == 2
    with pytest.raises(AppException):
        parse_roster(workbook(["홍길동", "1101", 2.5, 1, 5]))
    monkeypatch.setattr(promotion_roster, "monotonic", iter([0, 1, 11]).__next__)
    with pytest.raises(AppException, match="제한 시간"):
        parse_roster(output.getvalue())


@pytest.mark.security
async def test_invalid_multipart_returns_validation_error(monkeypatch, db_conn, redis_wrapper):
    async def session():
        yield db_conn

    def reject(*args, **kwargs):
        raise MultiPartException("private parser details")

    def forbidden(*args, **kwargs):
        pytest.fail("잘못된 multipart 요청은 XLSX 파싱 및 저장 전에 거부해야 합니다.")

    monkeypatch.setattr(routes, "get_db", session)
    monkeypatch.setitem(app.dependency_overrides, get_db, forbidden)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)
    monkeypatch.setattr(routes, "parse_roster", forbidden)
    auth = headers(db_conn)
    file = ("file", ("roster.xlsx", b"test"))
    year = ("target_year", (None, "2027"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for fields in (
            [file, year, year],
            [file, file, year],
            [file, year, ("meta", (None, "x" * 4097))],
            [file, year] + [(f"meta{i}", (None, "x")) for i in range(8)],
        ):
            response = await client.post(UPLOAD, headers=auth, files=fields)
            assert response.status_code == 400 and response.json()["code"] == "VALIDATION_ERROR"
        response = await client.post(UPLOAD, headers={**auth, "Content-Type": "multipart/form-data"}, content=b"broken")
        assert response.status_code == 400 and response.json()["code"] == "VALIDATION_ERROR"
        monkeypatch.setattr(Request, "form", reject)
        response = await client.post(UPLOAD, headers=auth, files=[file, year])
        assert response.status_code == 400 and response.json()["code"] == "VALIDATION_ERROR"
        assert "private parser details" not in response.text


def test_promotion_migration_chain():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    config = Config("alembic.ini")
    config.set_main_option("path_separator", "os")
    versions = ScriptDirectory.from_config(config)
    assert len(versions.get_heads()) == 1
    assert versions.get_revision("0004_promotions").down_revision == "0003_partc_criteria_imports"
    assert versions.get_revision("0003_partc_criteria_imports").down_revision == "0003_user_policy_consents"


def test_promotion_routes_registered_once():
    expected = {
        ("GET", "/api/v2/admin/promotions/roster-template"),
        ("GET", "/api/v2/admin/promotions/source-roster"),
        ("POST", "/api/v2/admin/promotions/assignments/connected"),
        ("POST", "/api/v2/admin/promotions/assignments/upload"),
        ("POST", "/api/v2/admin/promotions/confirm"),
        ("POST", "/api/v2/admin/promotions/prepare"),
        ("POST", "/api/v2/admin/promotions/preview"),
        ("PATCH", "/api/v2/admin/promotions/students/{student_id}/status"),
        ("POST", "/api/v2/admin/promotions/teachers/reassign"),
    }
    paths = app.openapi()["paths"]
    for method, template in expected:
        assert method.lower() in paths[template]
        # OpenAPI는 중복 등록을 한 항목으로 합치므로 실제 요청과 매칭되는 라우터 수도 검사합니다.
        path = re.sub(r"\{[^}]+\}", "1", template)
        scope = {"type": "http", "method": method, "path": path, "root_path": ""}
        matches = [route for route in app.routes if route.matches(scope)[0] is Match.FULL]
        assert len(matches) == 1, (method, template)


def test_prefilled_roster_template_round_trip():
    from io import BytesIO

    from openpyxl import load_workbook

    from services.promotion_roster import build_roster_template_xlsx, parse_roster

    raw = build_roster_template_xlsx(
        [
            {
                "name": "구범준",
                "grade": 1,
                "class_no": 1,
                "number": 1,
                "email": "goo@bssm.hs.kr",
                "department": "공통과정",
            }
        ]
    )
    wb = load_workbook(BytesIO(raw))
    ws = wb.active
    assert [c.value for c in ws[1]] == [
        "이름",
        "현재학년",
        "현재반",
        "현재번호",
        "이메일",
        "학년",
        "반",
        "번호",
        "학과",
    ]
    assert ws.cell(2, 6).value == 2
    ws.cell(2, 7, 1)
    ws.cell(2, 8, 1)
    ws.cell(2, 9, "소프트웨어개발과")
    out = BytesIO()
    wb.save(out)
    parsed = parse_roster(out.getvalue())
    assert parsed[(1, 1, 1)].grade == 2
    assert parsed[(1, 1, 1)].class_no == 1
    assert parsed[(1, 1, 1)].number == 1
