"""통합 감사 Part C 재현: 풀 획득 전 JWT, 요청 내 Actor, 연도별 인가, 정리 실패."""

import pytest
from test_volunteer_plans import form as plan_form
from test_volunteer_plans import headers
from test_volunteer_records import client as record_client
from test_volunteer_records import plan_conn as record_conn
from test_volunteer_records import submit

client = record_client
plan_conn = record_conn
pytestmark = pytest.mark.security


async def test_old_grace_homeroom_read_and_review_with_new_active_year(client, db_state):
    pid = (await client.post("/api/v2/volunteer/plans", headers=headers(db_state), data=plan_form())).json()["data"][
        "plan_id"
    ]
    rid = (await submit(client, db_state)).json()["data"]["volunteer_id"]
    foreign_pid = (
        await client.post("/api/v2/volunteer/plans", headers=headers(db_state, "student22"), data=plan_form())
    ).json()["data"]["plan_id"]
    db_state.academic_years[0].update(status="GRACE_PERIOD", is_activated=False)
    db_state.student_academic_records[0]["record_status"] = "PROMOTED"
    db_state.academic_years.append({"year_id": 3, "year": 2027, "status": "ACTIVE", "is_activated": True})
    db_state.teacher_yearly_assignments.append(
        {
            "assignment_id": 10,
            "teacher_id": 11,
            "year_id": 3,
            "position": "일반교사",
            "grade": None,
            "class": None,
            "is_active": True,
        }
    )
    teacher = headers(db_state, "homeroom21")
    assert (await client.get(f"/api/v2/volunteer/plans/{pid}", headers=teacher)).status_code == 200
    assert (await client.get(f"/api/v2/volunteer/records/{rid}", headers=teacher)).status_code == 200
    assert (await client.get("/api/v2/volunteer/plans", headers=teacher)).status_code == 403
    for path in [f"/api/v2/volunteer/plans/{foreign_pid}", "/api/v2/volunteer/plans/2147483647"]:
        assert (await client.get(path, headers=teacher)).status_code == 404
    r = await client.patch(
        f"/api/v2/volunteer/plans/{pid}/review", headers=teacher, json={"version": 1, "status": "APPROVED"}
    )
    assert r.status_code == 200, r.text
    db_state.teacher_yearly_assignments[0]["is_active"] = False
    assert (await client.get(f"/api/v2/volunteer/records/{rid}", headers=teacher)).status_code == 403
