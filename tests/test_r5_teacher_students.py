from __future__ import annotations

from typing import Any, Self
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from core.database import get_db, get_redis
from core.security import create_access_token
from main import app
from services import teacher_class_students as service


class _StudentsCursor:
    def __init__(self, conn: _StudentsDB) -> None:
        self._conn = conn
        self._base = conn.base.cursor()
        self._results: list[dict[str, Any]] = []

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        norm = " ".join(sql.split()).upper()
        self._results = []
        if "FROM ACADEMIC_YEARS" in norm:
            self._results = [{"year_id": 1, "year": 2026, "status": "ACTIVE"}]
            return
        if "FROM TEACHER_YEARLY_ASSIGNMENTS" in norm:
            tid = params[0]
            self._results = [
                {
                    "position": a["position"],
                    "grade": a["grade"],
                    "class_no": a["class"],
                    "year_id": a["year_id"],
                }
                for a in self._conn.base.state.teacher_yearly_assignments
                if a["teacher_id"] == tid and a["is_active"]
            ]
            return
        if "FROM STUDENT_ACADEMIC_RECORDS R JOIN STUDENTS S" in norm:
            grade, _, class_no, _, search = params[1], params[2], params[3], params[4], params[5]
            out = []
            for r in self._conn.records:
                if grade is not None and r["grade"] != grade:
                    continue
                if class_no is not None and r["class_no"] != class_no:
                    continue
                if search is not None:
                    code = str(r["grade"] * 1000 + r["class_no"] * 100 + r["number"])
                    if search not in r["name"] and search not in code:
                        continue
                out.append(dict(r))
            out.sort(key=lambda x: (x["grade"], x["class_no"], x["number"], x["student_id"]))
            self._results = out
            return
        await self._base.execute(sql, params)
        self._results = await self._base.fetchall()

    async def fetchone(self) -> dict[str, Any] | None:
        return self._results[0] if self._results else None

    async def fetchall(self) -> list[dict[str, Any]]:
        return list(self._results)


class _StudentsDB:
    def __init__(self, base_conn: Any, records: list[dict[str, Any]]) -> None:
        self.base = base_conn
        self.state = base_conn.state
        self.records = records

    def cursor(self, *args: Any, **kwargs: Any) -> _StudentsCursor:
        return _StudentsCursor(self)


def _auth_header(db_conn: Any, login_id: str) -> dict[str, str]:
    user = next(u for u in db_conn.state.users if u["id"] == login_id)
    return {"Authorization": "Bearer " + create_access_token(user["uuid"])}


async def test_grade_filter_without_class_and_score_sorting_across_pages(
    monkeypatch, db_conn, redis_wrapper
) -> None:
    records = [
        {"student_id": 101, "name": "강학생", "grade": 2, "class_no": 1, "number": 1},
        {"student_id": 102, "name": "김학생", "grade": 2, "class_no": 1, "number": 2},
        {"student_id": 103, "name": "박학생", "grade": 2, "class_no": 2, "number": 1},
        {"student_id": 104, "name": "이학생", "grade": 1, "class_no": 1, "number": 1},
    ]
    score_map = {101: 180.0, 102: 320.0, 103: 250.0, 104: 390.0}
    db = _StudentsDB(db_conn, records)

    async def fake_cohort(_conn, _cur, _ay, grade, class_no):
        return [
            {
                "student_id": r["student_id"],
                "total_score": score_map[r["student_id"]],
                "cert_status": "달성" if score_map[r["student_id"]] >= 250 else "미달성",
                "pending_count": 0,
                "net_point_total": 0.0,
                "volunteer_hours": 10.0,
            }
            for r in records
            if (grade is None or r["grade"] == grade) and (class_no is None or r["class_no"] == class_no)
        ]

    async def session():
        yield db

    monkeypatch.setattr(service, "cohort", fake_cohort)
    monkeypatch.setitem(app.dependency_overrides, get_db, session)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1) scope=all & grade=2 without class_no returns all classes of grade 2 sorted by score_desc across pages
        p1 = await client.get(
            "/api/v2/teachers/students?scope=all&grade=2&sort_by=score_desc&page=1&size=2",
            headers=_auth_header(db_conn, "homeroom21"),
        )
        assert p1.status_code == 200, p1.text
        assert [row["student_id"] for row in p1.json()["data"]] == [102, 103]
        assert p1.json()["metadata"]["total_elements"] == 3

        p2 = await client.get(
            "/api/v2/teachers/students?scope=all&grade=2&sort_by=score_desc&page=2&size=2",
            headers=_auth_header(db_conn, "homeroom21"),
        )
        assert p2.status_code == 200
        assert [row["student_id"] for row in p2.json()["data"]] == [101]

        # 2) score_asc
        asc = await client.get(
            "/api/v2/teachers/students?scope=all&grade=2&sort_by=score_asc&page=1&size=10",
            headers=_auth_header(db_conn, "homeroom21"),
        )
        assert asc.status_code == 200
        assert [row["student_id"] for row in asc.json()["data"]] == [101, 103, 102]

        # 3) grade=2 & class_no=1 filters only class 1
        cls1 = await client.get(
            "/api/v2/teachers/students?scope=all&grade=2&class_no=1",
            headers=_auth_header(db_conn, "homeroom21"),
        )
        assert cls1.status_code == 200
        assert [row["student_id"] for row in cls1.json()["data"]] == [101, 102]

        # 4) scope=mine still isolates homeroom teacher to their own class
        forbidden = await client.get(
            "/api/v2/teachers/students?scope=mine&grade=2&class_no=2",
            headers=_auth_header(db_conn, "homeroom21"),
        )
        assert forbidden.status_code == 403


async def test_pagination_75_students_without_duplicates_or_gaps(monkeypatch) -> None:
    conn, cur = MagicMock(), AsyncMock()
    conn.cursor.return_value.__aenter__.return_value = cur
    roster = [
        {"student_id": i, "name": f"학생{i:02d}", "grade": 2, "class_no": 1, "number": i}
        for i in range(1, 76)
    ]
    cur.fetchall.return_value = roster
    cohort_rows = [
        {
            "student_id": i,
            "total_score": float(i),
            "cert_status": "미달성",
            "pending_count": 0,
            "net_point_total": 0.0,
            "volunteer_hours": 0.0,
        }
        for i in range(1, 76)
    ]
    monkeypatch.setattr(service, "cohort", AsyncMock(return_value=cohort_rows))

    seen_ids: list[int] = []
    for page in (1, 2, 3):
        rows, meta = await service.list_class_students(
            conn, {"year": 2026, "year_id": 1}, {"grade": 2, "class_no": 1}, None, None, page, 30
        )
        assert meta.total_elements == 75
        seen_ids.extend(r["student_id"] for r in rows)

    assert len(seen_ids) == 75
    assert len(set(seen_ids)) == 75
    assert seen_ids == list(range(1, 76))


@pytest.mark.parametrize("sort_by", ["score_desc", "score_asc"])
async def test_score_sort_tie_breaker_is_deterministic(monkeypatch, sort_by: str) -> None:
    conn, cur = MagicMock(), AsyncMock()
    conn.cursor.return_value.__aenter__.return_value = cur
    cur.fetchall.return_value = [
        {"student_id": 10, "name": "나", "grade": 2, "class_no": 1, "number": 2},
        {"student_id": 11, "name": "가", "grade": 2, "class_no": 1, "number": 1},
    ]
    monkeypatch.setattr(
        service,
        "cohort",
        AsyncMock(
            return_value=[
                {"student_id": 10, "total_score": 100.0, "cert_status": "미달성", "pending_count": 0, "net_point_total": 0.0, "volunteer_hours": 0.0},
                {"student_id": 11, "total_score": 100.0, "cert_status": "미달성", "pending_count": 0, "net_point_total": 0.0, "volunteer_hours": 0.0},
            ]
        ),
    )
    rows, _ = await service.list_class_students(
        conn, {"year": 2026, "year_id": 1}, {"grade": 2, "class_no": 1}, None, None, 1, 20, sort_by=sort_by
    )
    assert [r["student_id"] for r in rows] == [11, 10]
