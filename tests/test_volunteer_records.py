"""VOL-07~11 HTTP 보안 회귀. 실제 인증/파일 코어와 결정론적 DB 더블 사용."""

from datetime import date, datetime
from decimal import Decimal

import pytest
from test_volunteer_plans import PlanConn, PlanCursor, headers
from test_volunteer_plans import client as plan_client

from routers.volunteer_plans import DISABLED_VOLUNTEER_SUBMIT_MESSAGE

client = plan_client

BASE = "/api/v2/volunteer/records"
pytestmark = pytest.mark.security


def seed_record(
    state,
    *,
    student_id=101,
    year_id=1,
    semester=2,
    source="EXCEL_1365",
    status="SUBMITTED",
    applied_hours=Decimal(1),
    approved_hours=None,
    is_holiday=False,
    has_no_classes=False,
    special_reason=None,
    file_path=None,
    plan_id=None,
    category="GENERAL",
    is_disciplinary=False,
    is_counted_as_volunteer=True,
):
    rid = max((r["volunteer_id"] for r in state.volunteer_records), default=0) + 1
    state.volunteer_records.append(
        {
            "volunteer_id": rid,
            "student_id": student_id,
            "year_id": year_id,
            "semester": semester,
            "plan_id": plan_id,
            "title": "봉사 실적",
            "location_type": "OUTSCHOOL",
            "category": category,
            "assistant_type": None,
            "organization": "지역 센터",
            "activity_date": date(2026, 12, 14),
            "applied_hours": applied_hours,
            "approved_hours": approved_hours,
            "is_holiday": is_holiday,
            "has_no_classes": has_no_classes,
            "special_reason": special_reason,
            "activity_content": "안전한 봉사 실적",
            "confirmation_number": "1365-test",
            "file_path": file_path,
            "original_filename": "confirm.txt" if file_path else None,
            "registered_by_uuid": None,
            "source": source,
            "status": status,
            "is_counted_as_volunteer": is_counted_as_volunteer,
            "is_disciplinary": is_disciplinary,
            "version": 1,
            "is_deleted": False,
            "review_comment": None,
            "reviewed_at": None,
            "reviewer_id": None,
            "created_at": datetime(2026, 12, 14),
            "updated_at": datetime(2026, 12, 14),
        }
    )
    return rid


def form(**changes):
    return {
        "title": "봉사 실적",
        "location_type": "OUTSCHOOL",
        "category": "GENERAL",
        "organization": "지역 센터",
        "activity_date": "2026-12-14",
        "applied_hours": "1",
        "activity_content": "안전한 봉사 실적",
        "confirmation_number": "1365-test",
        **changes,
    }


async def submit(client, state, login="student21", **changes):
    return await client.post(
        BASE,
        headers=headers(state, login),
        data=form(**changes),
        files={"file": ("confirm.txt", b"safe confirmation", "text/plain")},
    )


class RecordCursor(PlanCursor):
    async def execute(self, sql, params=()):
        norm = " ".join(sql.upper().split())
        state = self.conn.state
        self._results, self.rowcount = [], 0
        if "INSERT INTO VOLUNTEER_RECORDS" in norm:
            names = [
                "student_id",
                "year_id",
                "semester",
                "plan_id",
                "title",
                "location_type",
                "category",
                "assistant_type",
                "organization",
                "activity_date",
                "applied_hours",
                "is_holiday",
                "has_no_classes",
                "special_reason",
                "activity_content",
                "confirmation_number",
                "file_path",
                "original_filename",
                "registered_by_uuid",
            ]
            self.lastrowid = max((r["volunteer_id"] for r in state.volunteer_records), default=0) + 1
            state.volunteer_records.append(
                {
                    **dict(zip(names, params)),
                    "volunteer_id": self.lastrowid,
                    "source": "STUDENT",
                    "status": "SUBMITTED",
                    "approved_hours": None,
                    "is_counted_as_volunteer": True,
                    "is_disciplinary": False,
                    "version": 1,
                    "is_deleted": False,
                    "review_comment": None,
                    "reviewed_at": None,
                    "reviewer_id": None,
                    "created_at": datetime(2026, 12, 14),
                    "updated_at": datetime(2026, 12, 14),
                }
            )
            self.rowcount = 1
        elif norm.startswith("SELECT STUDENT_ID FROM STUDENTS") and "FOR UPDATE" in norm:
            self._results = [{"student_id": s["student_id"]} for s in state.students if s["student_id"] == params[0]]
        elif "FROM VOLUNTEER_PLANS" in norm and "AND STATUS = 'APPROVED'" in norm:
            self._results = [
                p.copy()
                for p in state.volunteer_plans
                if p["plan_id"] == params[0]
                and p["student_id"] == params[1]
                and p["year_id"] == params[2]
                and p["status"] == "APPROVED"
                and not p["is_deleted"]
            ]
        elif "AS HOURS" in norm and "FROM VOLUNTEER_RECORDS" in norm:
            if "ACTIVITY_DATE = %S" in norm:
                sid, day, excluded = params
                rows = [r for r in state.volunteer_records if r["student_id"] == sid and r["activity_date"] == day]
            else:
                sid, year, semester, excluded = params
                rows = [
                    r
                    for r in state.volunteer_records
                    if r["student_id"] == sid
                    and r["year_id"] == year
                    and r["semester"] == semester
                    and r["category"] == "ASSISTANT"
                ]
            total = sum(
                (
                    r["approved_hours"]
                    if r["status"] == "APPROVED" and r["approved_hours"] is not None
                    else r["applied_hours"]
                )
                for r in rows
                if r["volunteer_id"] != excluded
                and r["status"] in {"SUBMITTED", "APPROVED"}
                and not r["is_deleted"]
                and not r["is_disciplinary"]
                and r["is_counted_as_volunteer"]
            )
            self._results = [{"hours": Decimal(total)}]
        elif "FROM VOLUNTEER_RECORDS VR JOIN STUDENTS" in norm:
            detail = "WHERE VR.VOLUNTEER_ID" in norm
            if detail:
                rid, role, _, own, _, tid = params
                filters = (None,) * 5
            else:
                sid, _, status, _, year, _, source, _, semester, _, role, _, own, _, tid = params[:15]
                filters = (sid, status, year, source, semester)
            rows = []
            for r in state.volunteer_records:
                s = next(s for s in state.students if s["student_id"] == r["student_id"])
                if (
                    r["is_deleted"]
                    or s["is_deleted"]
                    or any(u["uuid"] == s["uuid"] and u["is_deleted"] for u in state.users)
                ):
                    continue
                if detail and r["volunteer_id"] != rid:
                    continue
                sid, status, year, source, semester = filters
                ay = next(y for y in state.academic_years if y["year_id"] == r["year_id"])
                if (
                    (sid and sid != r["student_id"])
                    or (status and status != r["status"])
                    or (year and year != ay["year"])
                    or (source and source != r["source"])
                    or (semester and semester != r["semester"])
                ):
                    continue
                if role == "student" and r["student_id"] != own:
                    continue
                if role == "teacher" and not any(
                    a["teacher_id"] == tid
                    and a["year_id"] == r["year_id"]
                    and a["is_active"]
                    and a["position"] in {"정담임", "부담임"}
                    and any(
                        ar["student_id"] == r["student_id"]
                        and ar["year_id"] == r["year_id"]
                        and ar["grade"] == a["grade"]
                        and ar["class"] == a["class"]
                        for ar in state.student_academic_records
                    )
                    for a in state.teacher_yearly_assignments
                ):
                    continue
                rows.append(r.copy())
            if detail:
                self._results = rows[:1]
            elif "COUNT(*)" in norm:
                self._results = [{"total": len(rows)}]
            else:
                self._results = sorted(rows, key=lambda r: -r["volunteer_id"])[params[16] : params[16] + params[15]]
        elif "FROM VOLUNTEER_RECORDS WHERE VOLUNTEER_ID" in norm:
            self._results = [
                r.copy() for r in state.volunteer_records if r["volunteer_id"] == params[0] and not r["is_deleted"]
            ]
        elif norm.startswith("UPDATE VOLUNTEER_RECORDS SET"):
            rid, version = params[-2:]
            row = next(
                (
                    r
                    for r in state.volunteer_records
                    if r["volunteer_id"] == rid and r["version"] == version and not r["is_deleted"]
                ),
                None,
            )
            if row is not None:
                if "IS_DELETED=TRUE" in norm:
                    row.update(status="CANCELLED", is_deleted=True)
                elif "APPROVED_HOURS=%S" in norm:
                    row.update(
                        title=params[0],
                        organization=params[1],
                        applied_hours=params[2],
                        approved_hours=params[3],
                        activity_content=params[4],
                        review_comment=params[5],
                    )
                else:
                    row.update(
                        title=params[0],
                        organization=params[1],
                        applied_hours=params[2],
                        activity_content=params[3],
                        status="SUBMITTED",
                        approved_hours=None,
                        reviewer_id=None,
                        review_comment=None,
                        reviewed_at=None,
                    )
                row["version"] += 1
                self.rowcount = 1
        else:
            return await super().execute(sql, params)
        self.conn.queries.append(norm)


class RecordConn(PlanConn):
    def cursor(self, *args, **kwargs):
        return RecordCursor(self)


@pytest.fixture
def plan_conn(db_state):
    return RecordConn(db_state)


async def test_student_record_direct_submission_and_mutation_disabled(client, db_state):
    rid = seed_record(db_state, student_id=101, source="STUDENT", status="SUBMITTED")
    r_post = await submit(client, db_state)
    assert r_post.status_code == 403 and r_post.json()["message"] == DISABLED_VOLUNTEER_SUBMIT_MESSAGE
    assert len(db_state.volunteer_records) == 1

    r_patch = await client.patch(
        f"{BASE}/{rid}",
        headers=headers(db_state),
        json={"version": 1, "activity_name": "수정", "hours": 1.5, "content": "보완"},
    )
    assert r_patch.status_code == 403 and r_patch.json()["message"] == DISABLED_VOLUNTEER_SUBMIT_MESSAGE

    r_del = await client.delete(f"{BASE}/{rid}?version=1", headers=headers(db_state))
    assert r_del.status_code == 403 and r_del.json()["message"] == DISABLED_VOLUNTEER_SUBMIT_MESSAGE
    assert db_state.volunteer_records[0]["version"] == 1


async def test_visibility_filters_general_teacher_and_oracle(client, db_state):
    rid = seed_record(db_state, student_id=101, source="EXCEL_1365", status="APPROVED", approved_hours=Decimal(1))
    other_id = seed_record(db_state, student_id=102, source="EXCEL_1365", status="APPROVED", approved_hours=Decimal(1))
    assert (await client.get(f"{BASE}/{rid}", headers=headers(db_state, "homeroom21"))).status_code == 200
    for target_id, login in [(rid, "student22"), (other_id, "homeroom21")]:
        hidden = await client.get(f"{BASE}/{target_id}", headers=headers(db_state, login))
        missing = await client.get(f"{BASE}/2147483647", headers=headers(db_state, login))
        assert hidden.status_code == missing.status_code == 404
        assert hidden.json() == missing.json()
    for path in [BASE, BASE + "/1"]:
        assert (await client.get(path, headers=headers(db_state, "normal_t"))).status_code == 403
    assert (await client.get(BASE, headers=headers(db_state, "homeroom21"))).json()["data"]["total"] == 1
    db_state.students[1]["is_deleted"] = True
    assert (await client.get(BASE, headers=headers(db_state, "admin01"))).json()["data"]["total"] == 1


async def test_admin_can_correct_and_delete_approved_record(client, db_state):
    rid = seed_record(db_state, student_id=101, source="STUDENT", status="SUBMITTED")
    # 관리자는 SUBMITTED 상태에서 approved_hours/review_comment 단독 정정 불가
    rejected_pending = await client.patch(
        f"{BASE}/{rid}",
        headers=headers(db_state, "admin01"),
        json={"version": 1, "approved_hours": 2, "review_comment": "잘못된 호출"},
    )
    assert rejected_pending.status_code == 400, rejected_pending.text
    assert db_state.volunteer_records[0]["version"] == 1
    assert db_state.volunteer_records[0]["approved_hours"] is None

    db_state.volunteer_records[0].update(status="APPROVED", approved_hours=Decimal(1), reviewer_id=10)
    # 학생은 403
    assert (
        await client.patch(f"{BASE}/{rid}", headers=headers(db_state), json={"version": 1, "approved_hours": 2})
    ).status_code == 403
    # 교사는 PATCH 정정 불가 (admin 전용)
    assert (
        await client.patch(
            f"{BASE}/{rid}", headers=headers(db_state, "homeroom21"), json={"version": 1, "approved_hours": 2}
        )
    ).status_code == 403
    # 관리자는 승인 완료 건의 인정 시간/사유 정정 가능
    patched = await client.patch(
        f"{BASE}/{rid}",
        headers=headers(db_state, "admin01"),
        json={"version": 1, "approved_hours": 2, "review_comment": "시간 오기재 정정"},
    )
    assert patched.status_code == 200, patched.text
    data = patched.json()["data"]
    assert data["status"] == "APPROVED"
    assert data["approved_hours"] == 2.0
    assert data["review_comment"] == "시간 오기재 정정"
    assert data["version"] == 2

    import json

    update_audit = next(
        a for a in reversed(db_state.system_audit_logs) if a["action_type"] == "VOLUNTEER_RECORD_UPDATE"
    )
    audit_details = (
        json.loads(update_audit["details"]) if isinstance(update_audit["details"], str) else update_audit["details"]
    )
    assert audit_details["after"]["admin_override"] is True
    assert "activity_content" in audit_details["before"]
    assert "activity_content" in audit_details["after"]

    assert (
        await client.patch(
            f"{BASE}/{rid}",
            headers=headers(db_state, "admin01"),
            json={"version": 1, "review_comment": "stale"},
        )
    ).status_code == 409

    cleared = await client.patch(
        f"{BASE}/{rid}",
        headers=headers(db_state, "admin01"),
        json={"version": 2, "review_comment": None},
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["data"]["review_comment"] is None
    assert cleared.json()["data"]["version"] == 3

    deleted = await client.delete(f"{BASE}/{rid}?version=3", headers=headers(db_state, "admin01"))
    assert deleted.status_code == 200, deleted.text
    assert db_state.volunteer_records[0]["status"] == "CANCELLED"
    assert db_state.volunteer_records[0]["is_deleted"] is True


async def test_rate_limit_precedes_invalid_form_and_redis_is_fail_closed(client, db_state, raw_redis):
    uid = next(u["uuid"] for u in db_state.users if u["id"] == "student21")
    await raw_redis.set("rl:volunteer:requests:" + uid, "60")
    assert (await submit(client, db_state, status="APPROVED")).status_code == 429
    raw_redis.fail_with = ConnectionError("Redis down")
    assert (await client.get(BASE, headers=headers(db_state))).status_code == 503


async def test_forbidden_actor_and_must_change(client, db_state):
    assert (await client.get(BASE)).status_code == 401
    assert (await submit(client, db_state, "homeroom21")).status_code == 403
    next(u for u in db_state.users if u["id"] == "student21")["must_change_password"] = True
    assert (await submit(client, db_state)).json()["code"] == "MUST_CHANGE_PASSWORD"


async def test_list_has_constant_sql_and_filters_user_soft_delete(client, db_state, plan_conn):
    seed_record(db_state, student_id=101, source="EXCEL_1365", status="APPROVED", approved_hours=Decimal(1))
    original = db_state.volunteer_records[0]
    start = len(plan_conn.queries)
    assert (await client.get(BASE, headers=headers(db_state, "homeroom21"))).status_code == 200
    single_count = len(plan_conn.queries) - start
    db_state.volunteer_records[:] = [dict(original, volunteer_id=i + 1) for i in range(100)]
    start = len(plan_conn.queries)
    r = await client.get(BASE + "?size=100", headers=headers(db_state, "homeroom21"))
    assert r.status_code == 200 and r.json()["data"]["total"] == 100
    assert len(plan_conn.queries) - start == single_count
    next(u for u in db_state.users if u["id"] == "student21")["is_deleted"] = True
    r = await client.get(BASE, headers=headers(db_state, "admin01"))
    assert r.json()["data"]["total"] == 0


async def test_record_download_uses_ownership_and_one_time_ticket(client, db_state, tmp_path):
    target_dir = tmp_path / "volunteer_records"
    target_dir.mkdir(parents=True, exist_ok=True)
    (target_dir / "confirm.txt").write_bytes(b"safe confirmation")
    attachment = "/uploads/volunteer_records/confirm.txt"
    seed_record(db_state, student_id=101, source="EXCEL_1365", status="APPROVED", approved_hours=Decimal(1), file_path=attachment)
    denied = await client.post(
        "/api/v2/uploads/ticket", headers=headers(db_state, "student22"), json={"file_path": attachment}
    )
    assert denied.status_code == 403
    ticket = await client.post(
        "/api/v2/uploads/ticket", headers=headers(db_state, "homeroom21"), json={"file_path": attachment}
    )
    assert ticket.status_code == 200, ticket.text
    url = ticket.json()["data"]["download_url"]
    downloaded = await client.get(url)
    assert downloaded.status_code == 200 and downloaded.content == b"safe confirmation"
    assert downloaded.headers["X-Content-Type-Options"] == "nosniff"
    assert (await client.get(url)).status_code == 401


async def test_admin_cleanup_in_closed_year(client, db_state):
    rid = seed_record(db_state, student_id=101, source="STUDENT", status="REJECTED")
    db_state.academic_years[0]["status"] = "CLOSED"
    db_state.students[0]["enrollment_status"] = "GRADUATED"
    assert (await client.delete(f"{BASE}/{rid}?version=1", headers=headers(db_state, "admin01"))).status_code == 200


def test_record_openapi_matches_strict_runtime_contract():
    from pathlib import Path

    import yaml

    from main import app

    runtime = app.openapi()
    published = yaml.safe_load(Path("docs/openapi_v2.yaml").read_text())
    assert {BASE, BASE + "/{record_id}"} <= runtime["paths"].keys()
    for path, methods in [(BASE, ["get", "post"]), (BASE + "/{record_id}", ["get", "patch", "delete"])]:
        assert all(method in published["paths"][path.removeprefix("/api/v2")] for method in methods)
    schemas = published["components"]["schemas"]
    assert schemas["PartCRecordCreate"]["additionalProperties"] is False
    assert "file" in schemas["PartCRecordCreate"]["required"]
    assert "version" in schemas["PartCRecordUpdate"]["required"]
    assert "file_path" not in schemas["PartCRecordUpdate"]["properties"]
    assert "student_name" not in schemas["PartCRecordView"]["properties"]
