from __future__ import annotations

import copy
import json
from typing import Any, Self

import httpx
import pytest

from core.database import get_db, get_redis
from core.security import create_access_token
from main import app
from routers import promotions as routes
from schemas.promotions import ALL_DELEGATED_PERMISSIONS
from services import promotions
from services.criteria_seed import OFFICIAL


class _PromotionDB:
    def __init__(self, base_conn: Any) -> None:
        self._base = base_conn
        self.state = base_conn.state
        self.promotion_batches: list[dict[str, Any]] = [
            {
                "batch_id": 1,
                "source_year_id": 1,
                "target_year_id": 2,
                "status": "PREVIEW",
                "roster_hash": None,
                "source_hash": None,
                "previewed_at": None,
                "teacher_mappings": None,
                "created_by": "00000000-0000-0000-0000-000000000001",
                "expired": False,
            }
        ]
        self.promotion_batch_items: list[dict[str, Any]] = []
        self.certification_policies: list[dict[str, Any]] = [
            {"policy_id": 1, "year_id": 2, "min_total_score": 200},
        ]
        self.certification_areas: list[dict[str, Any]] = [
            {"area_id": idx, "year_id": 2, "grade": 0, "name": name, "max_score": score}
            for idx, (name, _, score) in enumerate(OFFICIAL, 1)
        ]
        self.area_grade_thresholds: list[dict[str, Any]] = [
            {
                "area_id": a["area_id"],
                "year_id": 2,
                "grade": g,
                "s_threshold_pct": 90,
                "a_threshold_pct": 80,
                "b_threshold_pct": 70,
            }
            for a in self.certification_areas
            for g in range(4)
        ]
        self._snapshot: dict[str, Any] | None = None

    def cursor(self, *args: Any, **kwargs: Any) -> _PromotionCursor:
        return _PromotionCursor(self, self._base.cursor(*args, **kwargs))

    async def autocommit(self, enabled: bool) -> None:
        if not enabled and self._snapshot is None:
            self._snapshot = copy.deepcopy(
                {
                    "batches": self.promotion_batches,
                    "items": self.promotion_batch_items,
                    "years": self.state.academic_years,
                    "records": self.state.student_academic_records,
                    "students": self.state.students,
                    "assignments": self.state.teacher_yearly_assignments,
                    "delegations": self.state.teacher_delegated_permissions,
                }
            )
        elif enabled:
            self._snapshot = None
        await self._base.autocommit(enabled)

    async def commit(self) -> None:
        self._snapshot = None
        await self._base.commit()

    async def rollback(self) -> None:
        if self._snapshot is not None:
            self.promotion_batches = self._snapshot["batches"]
            self.promotion_batch_items = self._snapshot["items"]
            self.state.academic_years = self._snapshot["years"]
            self.state.student_academic_records = self._snapshot["records"]
            self.state.students = self._snapshot["students"]
            self.state.teacher_yearly_assignments = self._snapshot["assignments"]
            self.state.teacher_delegated_permissions = self._snapshot["delegations"]
            self._snapshot = None
        await self._base.rollback()


class _PromotionCursor:
    def __init__(self, conn: _PromotionDB, base_cur: Any) -> None:
        self._conn = conn
        self._base = base_cur
        self._results: list[dict[str, Any]] = []
        self.lastrowid = 0
        self.rowcount = 0

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def executemany(self, sql: str, seq_params: list[tuple[Any, ...]]) -> None:
        norm = " ".join(sql.split()).upper()
        if norm.startswith("INSERT INTO PROMOTION_BATCH_ITEMS"):
            for p in seq_params:
                new_id = len(self._conn.promotion_batch_items) + 1
                self._conn.promotion_batch_items.append(
                    {
                        "batch_item_id": new_id,
                        "batch_id": p[0],
                        "student_id": p[1],
                        "student_uid": p[2],
                        "student_name": p[3],
                        "prev_grade": p[4],
                        "prev_class": p[5],
                        "prev_number": p[6],
                        "next_grade": p[7],
                        "next_class": p[8],
                        "next_number": p[9],
                        "next_department": p[10],
                        "change_type": p[11],
                        "needs_review": bool(p[12]),
                        "is_confirmed": False,
                    }
                )
            self.rowcount = len(seq_params)
            return
        if norm.startswith("INSERT INTO STUDENT_ACADEMIC_RECORDS"):
            for p in seq_params:
                new_rec = max([r["record_id"] for r in self._conn.state.student_academic_records], default=0) + 1
                self._conn.state.student_academic_records.append(
                    {
                        "record_id": new_rec,
                        "student_id": p[0],
                        "year_id": p[1],
                        "grade": p[2],
                        "class": p[3],
                        "number": p[4],
                        "department": p[5],
                        "record_status": "ACTIVE",
                    }
                )
            self.rowcount = len(seq_params)
            return
        if norm.startswith("INSERT INTO NOTIFICATIONS"):
            for p in seq_params:
                new_id = len(self._conn.state.notifications) + 1
                self._conn.state.notifications.append(
                    {
                        "notification_id": new_id,
                        "recipient_uuid": p[0],
                        "category": "PROMOTION",
                        "title": "학적 변동 안내",
                        "message": p[1],
                        "target_type": "promotion_batches",
                        "target_id": str(p[2]),
                        "is_read": False,
                    }
                )
            self.rowcount = len(seq_params)
            return
        raise NotImplementedError(f"Unhandled executemany SQL: {norm}")

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        db = self._conn.state
        norm = " ".join(sql.split()).upper()
        self._results = []
        self.rowcount = 0

        if "SELECT YEAR_ID, YEAR FROM ACADEMIC_YEARS WHERE YEAR=%S" in norm:
            self._results = [
                {"year_id": y["year_id"], "year": y["year"]}
                for y in db.academic_years
                if y["year"] == params[0]
            ][:1]
            return

        if "SELECT YEAR_ID, YEAR FROM ACADEMIC_YEARS WHERE STATUS='ACTIVE'" in norm:
            self._results = [
                {"year_id": y["year_id"], "year": y["year"]}
                for y in db.academic_years
                if y["status"] == "ACTIVE"
            ][:1]
            return

        if "SELECT YEAR_ID,YEAR,STATUS,COPIED_FROM_YEAR_ID FROM ACADEMIC_YEARS" in norm:
            self._results = sorted(
                [dict(y) for y in db.academic_years if y["year"] in params],
                key=lambda y: y["year"],
            )
            return

        if "SELECT BATCH_ID FROM PROMOTION_BATCHES WHERE SOURCE_YEAR_ID=%S AND TARGET_YEAR_ID=%S" in norm:
            self._results = [
                {"batch_id": b["batch_id"]}
                for b in self._conn.promotion_batches
                if b["source_year_id"] == params[0]
                and b["target_year_id"] == params[1]
                and b["roster_hash"] is None
                and b["source_hash"] is None
            ][:1]
            return

        if "FROM STUDENTS S LEFT JOIN USERS SU ON SU.UUID=S.UUID JOIN STUDENT_ACADEMIC_RECORDS R" in norm:
            year_id = params[0]
            u_map = {u["uuid"]: u for u in db.users}
            out = []
            for r in db.student_academic_records:
                if r["year_id"] != year_id or r.get("record_status") not in ("ACTIVE", "RETAINED", "TRANSFERRED_IN", "LEAVE"):
                    continue
                s = next((st for st in db.students if st["student_id"] == r["student_id"]), None)
                if not s or s.get("is_deleted") or s.get("enrollment_status") not in ("ENROLLED", "RETAINED", "LEAVE_OF_ABSENCE"):
                    continue
                u = u_map.get(s.get("uuid") or "", {})
                if u and u.get("is_deleted"):
                    continue
                out.append(
                    {
                        "student_id": s["student_id"],
                        "student_uid": s["student_uid"],
                        "name": s["name"],
                        "current_grade": r["grade"],
                        "current_class": r["class"],
                        "current_number": r["number"],
                        "department": r.get("department"),
                        "enrollment_status": s["enrollment_status"],
                    }
                )
            out.sort(key=lambda x: (x["current_grade"], x["current_class"], x["current_number"], x["student_id"]))
            self._results = out
            return

        if "FROM STUDENTS S LEFT JOIN USERS SU ON SU.UUID=S.UUID LEFT JOIN STUDENT_ACADEMIC_RECORDS R" in norm:
            source_id = params[0]
            u_map = {u["uuid"]: u for u in db.users}
            out = []
            for s in db.students:
                if s.get("is_deleted") or s.get("enrollment_status") not in ("ENROLLED", "RETAINED", "LEAVE_OF_ABSENCE"):
                    continue
                u = u_map.get(s.get("uuid") or "", {})
                if u and u.get("is_deleted"):
                    continue
                r = next((rec for rec in db.student_academic_records if rec["student_id"] == s["student_id"] and rec["year_id"] == source_id), None)
                if r is not None and r.get("record_status") not in ("ACTIVE", "RETAINED", "TRANSFERRED_IN", "LEAVE"):
                    continue
                out.append(
                    {
                        "student_id": s["student_id"],
                        "student_uid": s["student_uid"],
                        "name": s["name"],
                        "uuid": s["uuid"],
                        "enrollment_status": s["enrollment_status"],
                        "admission_year": s["admission_year"],
                        "grade": r["grade"] if r else None,
                        "class_no": r["class"] if r else None,
                        "number": r["number"] if r else None,
                        "department": r.get("department") if r else None,
                        "record_status": r.get("record_status") if r else None,
                        "record_id": r["record_id"] if r else None,
                    }
                )
            out.sort(key=lambda x: x["student_id"])
            self._results = out
            return

        if "SELECT RECORD_ID FROM STUDENT_ACADEMIC_RECORDS WHERE YEAR_ID=%S LIMIT 1" in norm:
            self._results = [{"record_id": r["record_id"]} for r in db.student_academic_records if r["year_id"] == params[0]][:1]
            return

        if norm.startswith("UPDATE PROMOTION_BATCHES SET STATUS='CANCELLED',TEACHER_MAPPINGS=NULL WHERE TARGET_YEAR_ID=%S AND CREATED_BY=%S"):
            for b in self._conn.promotion_batches:
                if b["target_year_id"] == params[0] and b["created_by"] == params[1] and b["status"] == "PREVIEW" and b["roster_hash"] is not None:
                    b["status"] = "CANCELLED"
                    b["teacher_mappings"] = None
            return

        if norm.startswith("UPDATE PROMOTION_BATCHES SET STATUS='CANCELLED',TEACHER_MAPPINGS=NULL WHERE TARGET_YEAR_ID=%S AND STATUS='PREVIEW'"):
            for b in self._conn.promotion_batches:
                if b["target_year_id"] == params[0] and b["status"] == "PREVIEW" and b["roster_hash"] is not None:
                    b["status"] = "CANCELLED"
                    b["teacher_mappings"] = None
            return

        if norm.startswith("INSERT INTO PROMOTION_BATCHES"):
            new_id = len(self._conn.promotion_batches) + 1
            self._conn.promotion_batches.append(
                {
                    "batch_id": new_id,
                    "source_year_id": params[0],
                    "target_year_id": params[1],
                    "status": "PREVIEW",
                    "roster_hash": params[3],
                    "source_hash": params[4],
                    "previewed_at": None,
                    "teacher_mappings": None,
                    "created_by": params[2],
                    "expired": False,
                }
            )
            self.lastrowid = new_id
            self.rowcount = 1
            return

        if "FROM PROMOTION_BATCHES WHERE TARGET_YEAR_ID=%S AND SOURCE_YEAR_ID=%S" in norm:
            target, source, actor_uuid, token_hash, _ = params
            matches = [
                dict(b)
                for b in self._conn.promotion_batches
                if b["target_year_id"] == target
                and b["source_year_id"] == source
                and b["created_by"] == actor_uuid
                and b["roster_hash"] is not None
                and ((token_hash is None and b["status"] == "PREVIEW") or b["roster_hash"] == token_hash)
            ]
            matches.sort(key=lambda b: b["batch_id"], reverse=True)
            self._results = matches[:1]
            return

        if "FROM PROMOTION_BATCH_ITEMS WHERE BATCH_ID=%S" in norm:
            self._results = [dict(i) for i in self._conn.promotion_batch_items if i["batch_id"] == params[0]]
            return

        if norm.startswith("UPDATE PROMOTION_BATCHES SET PREVIEWED_AT="):
            for b in self._conn.promotion_batches:
                if b["batch_id"] == params[0]:
                    b["previewed_at"] = "2026-12-29 00:00:00"
            return

        if norm.startswith("UPDATE PROMOTION_BATCHES SET TEACHER_MAPPINGS=%S"):
            for b in self._conn.promotion_batches:
                if b["batch_id"] == params[1]:
                    b["teacher_mappings"] = params[0]
            return

        if "FROM CERTIFICATION_POLICIES WHERE YEAR_ID=%S" in norm:
            self._results = [dict(p) for p in self._conn.certification_policies if p["year_id"] == params[0]]
            return

        if "FROM CERTIFICATION_AREAS WHERE YEAR_ID=%S" in norm:
            self._results = [dict(a) for a in self._conn.certification_areas if a["year_id"] == params[0]]
            return

        if "FROM AREA_GRADE_THRESHOLDS WHERE YEAR_ID=%S" in norm:
            self._results = [dict(r) for r in self._conn.area_grade_thresholds if r["year_id"] == params[0]]
            return

        if "SELECT T.TEACHERS_ID FROM TEACHERS T" in norm:
            u_map = {u["uuid"]: u for u in db.users}
            self._results = [
                {"teachers_id": t["teachers_id"]}
                for t in db.teachers
                if not t.get("is_deleted")
                and (t.get("uuid") is None or (u_map.get(t["uuid"], {}).get("role") == 1 and not u_map.get(t["uuid"], {}).get("is_deleted")))
            ]
            return

        if "SELECT D.TEACHER_ID,D.PERMISSION_CODE FROM TEACHER_DELEGATED_PERMISSIONS" in norm:
            u_map = {u["uuid"]: u for u in db.users}
            t_map = {t["teachers_id"]: t for t in db.teachers}
            self._results = [
                {"teacher_id": d["teacher_id"], "permission_code": d["permission_code"]}
                for d in db.teacher_delegated_permissions
                if (t := t_map.get(d["teacher_id"])) is not None
                and not t.get("is_deleted")
                and (t.get("uuid") is None or (u_map.get(t["uuid"], {}).get("role") == 1 and not u_map.get(t["uuid"], {}).get("is_deleted")))
            ]
            return

        if norm.startswith("UPDATE TEACHER_YEARLY_ASSIGNMENTS SET IS_ACTIVE=FALSE"):
            target, g, c, pos, tid = params
            for a in db.teacher_yearly_assignments:
                if a["year_id"] == target and a["grade"] == g and a["class"] == c and a["position"] == pos and a["teacher_id"] != tid and a["is_active"]:
                    a["is_active"] = False
            return

        if norm.startswith("INSERT INTO TEACHER_YEARLY_ASSIGNMENTS"):
            tid, target, pos, g, c = params[:5]
            existing = next((a for a in db.teacher_yearly_assignments if a["teacher_id"] == tid and a["year_id"] == target), None)
            if existing:
                existing.update(position=pos, grade=g, **{"class": c}, is_active=True)
            else:
                db.teacher_yearly_assignments.append(
                    {"assignment_id": len(db.teacher_yearly_assignments) + 1, "teacher_id": tid, "year_id": target, "position": pos, "grade": g, "class": c, "is_active": True}
                )
            return

        if norm.startswith("DELETE FROM TEACHER_DELEGATED_PERMISSIONS WHERE TEACHER_ID=%S"):
            db.teacher_delegated_permissions = [d for d in db.teacher_delegated_permissions if d["teacher_id"] != params[0]]
            return

        if norm.startswith("INSERT INTO TEACHER_DELEGATED_PERMISSIONS"):
            db.teacher_delegated_permissions.append(
                {
                    "delegation_id": len(db.teacher_delegated_permissions) + 1,
                    "teacher_id": params[0],
                    "permission_code": params[1],
                    "granted_by_uuid": params[2],
                }
            )
            return

        if norm.startswith("UPDATE STUDENT_ACADEMIC_RECORDS R JOIN JSON_TABLE"):
            for rid, state in json.loads(params[0]):
                for r in db.student_academic_records:
                    if r["record_id"] == rid:
                        r["record_status"] = state
            return

        if norm.startswith("UPDATE STUDENTS S JOIN JSON_TABLE"):
            for sid, state, _end in json.loads(params[0]):
                for s in db.students:
                    if s["student_id"] == sid:
                        s["enrollment_status"] = state
            return

        if norm.startswith("UPDATE PROMOTION_BATCH_ITEMS SET IS_CONFIRMED=TRUE"):
            for i in self._conn.promotion_batch_items:
                if i["batch_id"] == params[0]:
                    i["is_confirmed"] = True
            return

        if norm.startswith("UPDATE PROMOTION_BATCHES SET STATUS='CONFIRMED'"):
            for b in self._conn.promotion_batches:
                if b["batch_id"] == params[1]:
                    b["status"] = "CONFIRMED"
            return

        if norm.startswith("UPDATE ACADEMIC_YEARS SET STATUS='GRACE_PERIOD',IS_ACTIVATED=FALSE"):
            for y in db.academic_years:
                if y["year_id"] == params[0]:
                    y["status"] = "GRACE_PERIOD"
                    y["is_activated"] = False
            return

        if norm.startswith("UPDATE ACADEMIC_YEARS SET STATUS='ACTIVE',IS_ACTIVATED=TRUE"):
            for y in db.academic_years:
                if y["year_id"] == params[0]:
                    y["status"] = "ACTIVE"
                    y["is_activated"] = True
            return

        await self._base.execute(sql, params)
        self._results = await self._base.fetchall()
        self.lastrowid = self._base.lastrowid
        self.rowcount = self._base.rowcount

    async def fetchone(self) -> dict[str, Any] | None:
        return self._results[0] if self._results else None

    async def fetchall(self) -> list[dict[str, Any]]:
        return list(self._results)


def _setup_promotion_db(db_conn: Any) -> _PromotionDB:
    db_conn.state.academic_years.append(
        {"year_id": 2, "year": 2027, "status": "GRACE_PERIOD", "is_activated": False, "copied_from_year_id": 1}
    )
    # Adjust student 101 to 1-1-1 and student 102 to 3-2-3 for connected promotion & graduation testing
    db_conn.state.student_academic_records[0].update({"grade": 1, "class": 1, "number": 1})
    db_conn.state.student_academic_records[1].update({"grade": 3, "class": 2, "number": 3})
    return _PromotionDB(db_conn)


def _admin_headers(db_conn: Any) -> dict[str, str]:
    admin = next(u for u in db_conn.state.users if u["id"] == "admin01")
    return {"Authorization": "Bearer " + create_access_token(admin["uuid"])}


async def test_source_roster_and_connected_promotion_confirm_without_teacher_mappings(
    monkeypatch, db_conn, redis_wrapper
) -> None:
    promo_db = _setup_promotion_db(db_conn)
    monkeypatch.setattr(promotions, "save_graduation", lambda *args, **kwargs: _noop())

    async def _noop() -> None:
        return None

    async def session():
        yield promo_db

    monkeypatch.setattr(routes, "get_db", session)
    monkeypatch.setitem(app.dependency_overrides, get_db, session)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)

    headers = _admin_headers(db_conn)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        roster_res = await client.get("/api/v2/admin/promotions/source-roster?target_year=2027", headers=headers)
        assert roster_res.status_code == 200, roster_res.text
        roster_data = roster_res.json()["data"]
        assert roster_data["source_year"] == 2026
        assert roster_data["target_year"] == 2027
        assert [s["student_id"] for s in roster_data["students"]] == [101, 102]

        connected_res = await client.post(
            "/api/v2/admin/promotions/assignments/connected",
            headers=headers,
            json={
                "target_year": 2027,
                "entries": [
                    {
                        "current_grade": 1,
                        "current_class": 1,
                        "current_number": 1,
                        "next_grade": 2,
                        "next_class": 3,
                        "next_number": 5,
                    },
                    {
                        "student_id": 102,
                        "current_grade": 3,
                        "current_class": 2,
                        "current_number": 3,
                    },
                ],
            },
        )
        assert connected_res.status_code == 200, connected_res.text
        token = connected_res.json()["data"]["roster_token"]

        preview_res = await client.post(
            "/api/v2/admin/promotions/preview",
            headers=headers,
            json={"target_year": 2027, "roster_token": token},
        )
        assert preview_res.status_code == 200, preview_res.text
        preview_data = preview_res.json()["data"]
        assert preview_data["normal_promoted_count"] == 1
        assert preview_data["graduates_count"] == 1
        assert all(not p["needs_review"] for p in preview_data["promotions"])

        # Confirm succeeds without teacher reassignment (teacher_mappings is None)
        confirm_res = await client.post(
            "/api/v2/admin/promotions/confirm",
            headers=headers,
            json={"target_year": 2027, "roster_token": token},
        )
        assert confirm_res.status_code == 200, confirm_res.text
        conf_data = confirm_res.json()["data"]
        assert conf_data["promoted_count"] == 1
        assert conf_data["graduated_count"] == 1
        assert conf_data["academic_records_created"] == 1

    new_rec = next(
        r for r in db_conn.state.student_academic_records if r["student_id"] == 101 and r["year_id"] == 2
    )
    assert (new_rec["grade"], new_rec["class"], new_rec["number"]) == (2, 3, 5)
    grad_stu = next(s for s in db_conn.state.students if s["student_id"] == 102)
    assert grad_stu["enrollment_status"] == "GRADUATED"


@pytest.mark.parametrize(
    "entries",
    [
        # Unmatched student
        [{"current_grade": 1, "current_class": 9, "current_number": 9, "next_grade": 2, "next_class": 1, "next_number": 1}],
        # Invalid grade jump 1 -> 3
        [{"current_grade": 1, "current_class": 1, "current_number": 1, "next_grade": 3, "next_class": 1, "next_number": 1}],
        # Grade 1 cannot GRADUATE
        [{"student_id": 101, "action": "GRADUATE"}],
        # Partial next placement
        [{"student_id": 101, "next_grade": 2, "next_class": 1}],
        # Duplicate next seat
        [
            {"student_id": 101, "next_grade": 2, "next_class": 1, "next_number": 1},
            {"student_id": 102, "next_grade": 2, "next_class": 1, "next_number": 1},
        ],
    ],
)
async def test_connected_promotion_validation_errors(monkeypatch, db_conn, redis_wrapper, entries) -> None:
    promo_db = _setup_promotion_db(db_conn)

    async def session():
        yield promo_db

    monkeypatch.setattr(routes, "get_db", session)
    monkeypatch.setitem(app.dependency_overrides, get_db, session)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        res = await client.post(
            "/api/v2/admin/promotions/assignments/connected",
            headers=_admin_headers(db_conn),
            json={"target_year": 2027, "entries": entries},
        )
    assert res.status_code == 400 and res.json()["code"] == "VALIDATION_ERROR"


async def test_connected_promotion_rejects_duplicate_seat_and_duplicate_student(
    monkeypatch, db_conn, redis_wrapper
) -> None:
    promo_db = _setup_promotion_db(db_conn)
    db_conn.state.student_academic_records[1].update({"grade": 1, "class": 1, "number": 2})

    async def session():
        yield promo_db

    monkeypatch.setattr(routes, "get_db", session)
    monkeypatch.setitem(app.dependency_overrides, get_db, session)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)

    headers = _admin_headers(db_conn)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        dup_student = await client.post(
            "/api/v2/admin/promotions/assignments/connected",
            headers=headers,
            json={
                "target_year": 2027,
                "entries": [
                    {"student_id": 101, "next_grade": 2, "next_class": 1, "next_number": 1},
                    {"current_grade": 1, "current_class": 1, "current_number": 1, "next_grade": 2, "next_class": 1, "next_number": 2},
                ],
            },
        )
        assert dup_student.status_code == 400 and dup_student.json()["code"] == "VALIDATION_ERROR"

        dup_seat = await client.post(
            "/api/v2/admin/promotions/assignments/connected",
            headers=headers,
            json={
                "target_year": 2027,
                "entries": [
                    {"student_id": 101, "next_grade": 2, "next_class": 1, "next_number": 1},
                    {"student_id": 102, "next_grade": 2, "next_class": 1, "next_number": 1},
                ],
            },
        )
        assert dup_seat.status_code == 400 and dup_seat.json()["code"] == "VALIDATION_ERROR"


async def test_r6_promotion_reassign_auto_applies_delegated_permissions(
    monkeypatch, db_conn, redis_wrapper
) -> None:
    promo_db = _setup_promotion_db(db_conn)
    # Add teacher 12 (일반교사) and legacy delegated permission on teacher 11
    async def _noop() -> None:
        return None

    monkeypatch.setattr(promotions, "save_graduation", lambda *args, **kwargs: _noop())

    async def session():
        yield promo_db

    monkeypatch.setattr(routes, "get_db", session)
    monkeypatch.setitem(app.dependency_overrides, get_db, session)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis_wrapper)

    headers = _admin_headers(db_conn)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1) Manual delegated_permissions must be rejected
        rejected = await client.post(
            "/api/v2/admin/promotions/teachers/reassign",
            headers=headers,
            json={
                "target_year": 2027,
                "mappings": [
                    {
                        "teacher_id": 11,
                        "grade": 2,
                        "class_num": 1,
                        "position": "정담임",
                        "delegated_permissions": ["BATCH_CONFIRM"],
                    }
                ],
            },
        )
        assert rejected.status_code == 400 and rejected.json()["code"] == "VALIDATION_ERROR"

        # 2) Connected upload + preview -> reassign teacher 12 as 부담임 (while teacher 11 still has legacy DB permission)
        up = await client.post(
            "/api/v2/admin/promotions/assignments/connected",
            headers=headers,
            json={
                "target_year": 2027,
                "entries": [
                    {"student_id": 101, "next_grade": 2, "next_class": 1, "next_number": 1},
                    {"student_id": 102, "action": "GRADUATE"},
                ],
            },
        )
        token = up.json()["data"]["roster_token"]
        await client.post("/api/v2/admin/promotions/preview", headers=headers, json={"target_year": 2027, "roster_token": token})

        # Unmapped teacher 11 with legacy teacher_delegated_permissions must NOT block reassign
        reassign_ok = await client.post(
            "/api/v2/admin/promotions/teachers/reassign",
            headers=headers,
            json={
                "target_year": 2027,
                "mappings": [
                    {"teacher_id": 12, "grade": 2, "class_num": 1, "position": "부담임"},
                ],
            },
        )
        assert reassign_ok.status_code == 200, reassign_ok.text

        confirm_ok = await client.post(
            "/api/v2/admin/promotions/confirm",
            headers=headers,
            json={"target_year": 2027, "roster_token": token},
        )
        assert confirm_ok.status_code == 200, confirm_ok.text

    t12_perms = {
        d["permission_code"]
        for d in db_conn.state.teacher_delegated_permissions
        if d["teacher_id"] == 12
    }
    assert t12_perms == set(ALL_DELEGATED_PERMISSIONS)
