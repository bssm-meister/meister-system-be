"""BE-5 tests: NEIS student dry-run diff preview and class preview endpoint."""

from __future__ import annotations

import base64
from contextlib import asynccontextmanager
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from openpyxl import Workbook

from core.database import get_redis
from core.security import create_access_token
from main import app
from schemas.school import NeisPreview, NeisSync, Synced
from services import neis


def make_xlsx(*rows) -> bytes:
    stream = BytesIO()
    wb = Workbook()
    for row in rows:
        wb.active.append(row)
    wb.save(stream)
    return stream.getvalue()


HEADERS = ["아이디", "이름", "이메일", "학생고유번호", "학년", "반", "번호"]


def test_neis_preview_routes_registered_and_secured():
    schema = app.openapi()["paths"]
    preview_path = "/api/v2/admin/neis/classes/{grade}/{class_no}/preview"
    sync_path = "/api/v2/admin/neis/sync-students"
    assert preview_path in schema and "get" in schema[preview_path]
    assert schema[preview_path]["get"]["security"]
    assert sync_path in schema and "post" in schema[sync_path]
    assert schema[sync_path]["post"]["security"]


def test_neis_sync_dry_run_schema():
    default = NeisSync(year=2026, grade=2)
    assert default.dry_run is False

    dry = NeisSync(year=2026, grade=2, class_no=1, dry_run=True)
    assert dry.dry_run is True

    synced = Synced(synced_count=0, updated_students=1, new_students=1, dry_run=True)
    assert synced.dry_run is True
    assert synced.summary is None and synced.items is None


async def test_preview_students_classifies_all_four_statuses(monkeypatch):
    xlsx = make_xlsx(
        HEADERS,
        ["stu_same", "김동일", "same@bssm.hs.kr", "U001", 2, 1, 1],
        ["stu_chg", "박개명", "chg@bssm.hs.kr", "U002", 2, 1, 2],
        ["stu_mis", "최불일치", "mis@bssm.hs.kr", "U003", 2, 1, 3],
        ["stu_new", "정신규", "new@bssm.hs.kr", "U004", 2, 1, 4],
        ["stu_other_cls", "다른반", "other@bssm.hs.kr", "U999", 2, 2, 1],
    )
    actor = SimpleNamespace(uuid=str(uuid4()), id="admin01", role="admin")
    import_called = AsyncMock()
    monkeypatch.setattr(neis, "import_accounts", import_called)

    class FakeCursor:
        def __init__(self):
            self._q = [
                {"year_id": 10, "year": 2026, "status": "ACTIVE"},  # school_year
                [  # students by uid
                    {
                        "student_id": 1,
                        "student_uid": "U001",
                        "name": "김동일",
                        "email": "same@bssm.hs.kr",
                        "enrollment_status": "ENROLLED",
                        "is_deleted": 0,
                        "admission_year": 2025,
                        "id": "stu_same",
                        "role": 0,
                        "account_email": "same@bssm.hs.kr",
                        "disabled": 0,
                    },
                    {
                        "student_id": 2,
                        "student_uid": "U002",
                        "name": "박구명",
                        "email": "chg@bssm.hs.kr",
                        "enrollment_status": "ENROLLED",
                        "is_deleted": 0,
                        "admission_year": 2025,
                        "id": "stu_chg",
                        "role": 0,
                        "account_email": "chg@bssm.hs.kr",
                        "disabled": 0,
                    },
                    {
                        "student_id": 3,
                        "student_uid": "U003",
                        "name": "최불일치",
                        "email": "mis@bssm.hs.kr",
                        "enrollment_status": "ENROLLED",
                        "is_deleted": 0,
                        "admission_year": 2025,
                        "id": "different_login_id",
                        "role": 0,
                        "account_email": "mis@bssm.hs.kr",
                        "disabled": 0,
                    },
                ],
                [  # student_academic_records
                    {"student_id": 1, "department": None, "grade": 2, "class_no": 1, "number": 1, "record_status": "ACTIVE"},
                    {"student_id": 2, "department": None, "grade": 2, "class_no": 1, "number": 5, "record_status": "ACTIVE"},
                    {"student_id": 3, "department": None, "grade": 2, "class_no": 1, "number": 3, "record_status": "ACTIVE"},
                ],
                [  # existing users by id/email
                    {"id": "stu_same", "email": "same@bssm.hs.kr"},
                    {"id": "stu_chg", "email": "chg@bssm.hs.kr"},
                ],
                [],  # existing students by email
                [  # active seats
                    {"student_uid": "U001", "grade": 2, "class_no": 1, "number": 1},
                    {"student_uid": "U002", "grade": 2, "class_no": 1, "number": 5},
                    {"student_uid": "U003", "grade": 2, "class_no": 1, "number": 3},
                ],
            ]

        async def execute(self, _sql, _params=()):
            pass

        async def fetchone(self):
            return self._q.pop(0)

        async def fetchall(self):
            return self._q.pop(0)

    @asynccontextmanager
    async def fake_op(*_args, **_kwargs):
        yield object(), FakeCursor()

    monkeypatch.setattr(neis, "operation", fake_op)

    body = NeisSync(
        year=2026,
        grade=2,
        class_no=1,
        dry_run=True,
        roster_base64=base64.b64encode(xlsx).decode(),
    )
    res = await neis.sync_students(actor, "127.0.0.1", body, redis=None, request=None)
    import_called.assert_not_awaited()

    validated = Synced.model_validate(res)
    assert validated.dry_run is True
    assert validated.synced_count == 0
    assert validated.new_students == 1
    assert validated.updated_students == 1
    assert validated.summary.model_dump() == {
        "total": 4,
        "new_count": 1,
        "changed_count": 1,
        "mismatch_count": 1,
        "unchanged_count": 1,
    }
    by_uid = {item.student_uid: item for item in validated.items}
    assert by_uid["U001"].status == "UNCHANGED"
    assert by_uid["U002"].status == "CHANGED"
    assert by_uid["U002"].current_name == "박구명"
    assert by_uid["U002"].current_number == 5
    assert "이름 변경" in by_uid["U002"].reason and "번호 변경" in by_uid["U002"].reason
    assert by_uid["U003"].status == "MISMATCH"
    assert by_uid["U003"].reason is not None
    assert by_uid["U004"].status == "NEW"
    assert by_uid["U004"].current_grade is None


async def test_preview_class_students_db_only_and_inbox(monkeypatch, tmp_path):
    actor = SimpleNamespace(uuid=str(uuid4()), id="admin01", role="admin")
    monkeypatch.setattr(neis, "INBOX", tmp_path)

    class DbOnlyCursor:
        def __init__(self):
            self._q = [
                {"year_id": 10, "year": 2026, "status": "ACTIVE"},
                [
                    {
                        "student_uid": "U001",
                        "id": "student21",
                        "name": "홍길동",
                        "grade": 2,
                        "class_no": 1,
                        "number": 1,
                    }
                ],
            ]

        async def execute(self, _sql, _params=()):
            pass

        async def fetchone(self):
            return self._q.pop(0)

        async def fetchall(self):
            return self._q.pop(0)

    db_cur = DbOnlyCursor()

    @asynccontextmanager
    async def fake_op_db(*_args, **_kwargs):
        yield object(), db_cur

    monkeypatch.setattr(neis, "operation", fake_op_db)
    preview = await neis.preview_class_students(actor, "127.0.0.1", 2026, 2, 1)
    model = NeisPreview.model_validate(preview)
    assert model.roster_source == "DB_ONLY"
    assert model.summary.total == 1
    assert model.summary.unchanged_count == 1
    assert model.items[0].status == "UNCHANGED"
    assert model.items[0].current_name == "홍길동"

    # Now place inbox file -> roster_source="INBOX"
    xlsx = make_xlsx(HEADERS, ["new21", "신입생", "new21@bssm.hs.kr", "U777", 2, 1, 2])
    (tmp_path / "2026.xlsx").write_bytes(xlsx)

    class InboxCursor:
        def __init__(self):
            self._q = [
                {"year_id": 10, "year": 2026, "status": "ACTIVE"},
                [],  # by_uid
                [],  # existing_users
                [],  # existing_students emails
                [],  # active seats
            ]

        async def execute(self, _sql, _params=()):
            pass

        async def fetchone(self):
            return self._q.pop(0)

        async def fetchall(self):
            return self._q.pop(0)

    inbox_cur = InboxCursor()

    @asynccontextmanager
    async def fake_op_inbox(*_args, **_kwargs):
        yield object(), inbox_cur

    monkeypatch.setattr(neis, "operation", fake_op_inbox)
    inbox_preview = await neis.preview_class_students(actor, "127.0.0.1", 2026, 2, 1)
    inbox_model = NeisPreview.model_validate(inbox_preview)
    assert inbox_model.roster_source == "INBOX"
    assert inbox_model.summary.new_count == 1
    assert inbox_model.items[0].status == "NEW"


async def test_preview_class_students_ignores_symlink(monkeypatch, tmp_path):
    monkeypatch.setattr(neis, "INBOX", tmp_path)
    real = tmp_path / "real.xlsx"
    real.write_bytes(make_xlsx(HEADERS, ["s1", "가나다", "s1@bssm.hs.kr", "U1", 2, 1, 1]))
    (tmp_path / "2026.xlsx").symlink_to(real)
    assert neis.read_inbox_if_exists(2026) is None


async def test_preview_detects_seat_conflict_and_duplicate_login_for_new(monkeypatch):
    xlsx = make_xlsx(
        HEADERS,
        ["dup_id", "신규A", "a@bssm.hs.kr", "UNEW1", 2, 1, 1],
        ["ok_id", "신규B", "b@bssm.hs.kr", "UNEW2", 2, 1, 2],
    )
    actor = SimpleNamespace(uuid=str(uuid4()), id="admin01", role="admin")

    class FakeCursor:
        def __init__(self):
            self._q = [
                {"year_id": 10, "year": 2026, "status": "ACTIVE"},
                [],  # by_uid
                [{"id": "dup_id", "email": "other@bssm.hs.kr"}],  # existing login id
                [],  # existing student emails
                [{"student_uid": "UEXIST", "grade": 2, "class_no": 1, "number": 2}],  # seat 2 occupied
            ]

        async def execute(self, _sql, _params=()):
            pass

        async def fetchone(self):
            return self._q.pop(0)

        async def fetchall(self):
            return self._q.pop(0)

    @asynccontextmanager
    async def fake_op(*_args, **_kwargs):
        yield object(), FakeCursor()

    monkeypatch.setattr(neis, "operation", fake_op)
    body = NeisSync(year=2026, grade=2, class_no=1, dry_run=True, roster_base64=base64.b64encode(xlsx).decode())
    res = await neis.sync_students(actor, "127.0.0.1", body, redis=None, request=None)
    assert res["summary"]["mismatch_count"] == 2
    assert res["summary"]["new_count"] == 0
    assert "아이디" in res["items"][0]["reason"]
    assert "학급 번호" in res["items"][1]["reason"]


@pytest.mark.security
async def test_neis_preview_endpoint_rbac_and_response(monkeypatch, db_conn, redis_wrapper):
    from services import volunteer_db

    async def session():
        yield db_conn

    monkeypatch.setattr(volunteer_db, "get_db", session)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/api/v2/admin/neis/classes/2/1/preview")).status_code == 401

        for login_id in ("student21", "homeroom21"):
            user = next(u for u in db_conn.state.users if u["id"] == login_id)
            token = create_access_token(user["uuid"])
            resp = await client.get(
                "/api/v2/admin/neis/classes/2/1/preview",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert resp.status_code == 403

        admin = next(u for u in db_conn.state.users if u["id"] == "admin01")
        token = create_access_token(admin["uuid"])
        fake_preview = {
            "year": 2026,
            "grade": 2,
            "class_no": 1,
            "roster_source": "DB_ONLY",
            "summary": {
                "total": 0,
                "new_count": 0,
                "changed_count": 0,
                "mismatch_count": 0,
                "unchanged_count": 0,
            },
            "items": [],
        }
        monkeypatch.setattr(neis, "preview_class_students", AsyncMock(return_value=fake_preview))
        ok = await client.get(
            "/api/v2/admin/neis/classes/2/1/preview?year=2026",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert ok.status_code == 200
        assert ok.json()["data"]["roster_source"] == "DB_ONLY"

        # Invalid grade path param rejected
        bad = await client.get(
            "/api/v2/admin/neis/classes/5/1/preview",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert bad.status_code == 400
