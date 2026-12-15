"""Run against an empty, disposable MySQL schema initialized from databases_v2.sql."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import asyncmy
import pytest
from asyncmy.cursors import DictCursor

from core.config import get_settings
from core.exceptions import AppException
from schemas.promotions import Prepare, Reassign, Review, RosterRequest, RosterRow
from services import promotions, years
from services.criteria_seed import seed


@pytest.mark.integration
async def test_promotion_flow(mysql_conn, monkeypatch):
    if not get_settings().DATABASE_NAME.startswith("promotion_test_"):
        pytest.skip("Requires a disposable promotion_test_* schema. This test commits.")
    actor = SimpleNamespace(uuid="admin-33", role="admin", name="관리자", id="admin")
    async with mysql_conn.cursor(cursor=DictCursor) as cur:
        await cur.execute("SELECT COUNT(*) AS n FROM academic_years")
        assert (await cur.fetchone())["n"] == 0
        await cur.execute(
            "INSERT INTO users(uuid,id,password,role) VALUES ('admin-33','admin','unused',2),('s1','s1','unused',0)"
        )
        await cur.execute("INSERT INTO academic_years(year,status,is_activated) VALUES (2026,'ACTIVE',TRUE)")
        year = cur.lastrowid
        await seed(cur, year)
        await cur.execute("INSERT INTO teachers(name,email) VALUES ('교사','teacher@example.org')")
        teacher = cur.lastrowid
        await cur.execute("""INSERT INTO students(student_uid,uuid,name,email,admission_year)
            VALUES ('001','s1','학생','s1@example.org',2026),('002',NULL,'졸업','s2@example.org',2026)""")
        await cur.execute(
            """INSERT INTO student_academic_records(student_id,year_id,grade,`class`,number)
            SELECT student_id,%s,IF(student_uid='001',1,3),1,1 FROM students""",
            (year,),
        )
        await cur.execute("SELECT student_id FROM students WHERE student_uid='002'")
        graduate = (await cur.fetchone())["student_id"]
    await mysql_conn.commit()
    args = (mysql_conn, actor)
    prep = Prepare(source_year=2026, target_year=2027)
    assert (await promotions.prepare(*args, prep, None)).status == "GRACE_PERIOD"
    with pytest.raises(AppException) as conflict:
        await promotions.prepare(*args, prep, None)
    assert conflict.value.status_code == 409
    roster = {"001": RosterRow(student_uid="001", grade=2, class_no=3, number=4)}
    first = await promotions.upload(*args, 2027, roster, None)
    upload = await promotions.upload(*args, 2027, roster, None)
    with pytest.raises(AppException) as stale:
        await promotions.preview(*args, RosterRequest(target_year=2027, roster_token=first.roster_token), None)
    assert stale.value.status_code == 404
    body = RosterRequest(target_year=2027, roster_token=upload.roster_token)
    with pytest.raises(AppException) as forbidden:
        await promotions.preview(mysql_conn, SimpleNamespace(uuid="other"), body, None)
    assert forbidden.value.status_code == 404
    view = await promotions.preview(*args, body, None)
    assert view.normal_promoted_count == view.graduates_count == 1
    mapping = Reassign(
        target_year=2027,
        mappings=[
            {
                "teacher_id": teacher,
                "position": "정담임",
                "grade": 2,
                "class_num": 3,
                "delegated_permissions": ["EXCEL_UPLOAD"],
            }
        ],
    )
    await promotions.reassign(*args, mapping, None)
    with pytest.raises(AppException) as incomplete:
        await promotions.confirm(*args, body, None)
    assert incomplete.value.status_code == 400
    await promotions.review(
        *args, graduate, Review(roster_token=body.roster_token, enrollment_status="GRADUATED"), None
    )
    async with mysql_conn.cursor() as cur:
        await cur.execute("UPDATE student_academic_records SET number=2 WHERE student_id=%s", (graduate,))
    with pytest.raises(AppException) as changed:
        await promotions.confirm(*args, body, None)
    assert changed.value.status_code == 409
    async with mysql_conn.cursor() as cur:
        await cur.execute("UPDATE student_academic_records SET number=1 WHERE student_id=%s", (graduate,))
    with monkeypatch.context() as patch:
        patch.setattr(years, "record_audit_log", AsyncMock(side_effect=RuntimeError("audit unavailable")))
        with pytest.raises(RuntimeError, match="audit unavailable"):
            await promotions.confirm(*args, body, None)
    async with mysql_conn.cursor() as cur:
        await cur.execute("SELECT COUNT(*) FROM teacher_yearly_assignments")
        assert (await cur.fetchone())[0] == 0
        await cur.execute("SELECT COUNT(*) FROM student_certification_snapshots")
        assert (await cur.fetchone())[0] == 0
    cfg = get_settings()
    other = await asyncmy.connect(
        host=cfg.DATABASE_HOST,
        port=cfg.DATABASE_PORT,
        user=cfg.DATABASE_USER,
        password=cfg.DATABASE_PASSWORD,
        db=cfg.DATABASE_NAME,
        charset="utf8mb4",
        autocommit=True,
    )
    try:
        outcomes = await asyncio.gather(
            promotions.confirm(*args, body, None), promotions.confirm(other, actor, body, None), return_exceptions=True
        )
    finally:
        other.close()
    conflicts = [r for r in outcomes if isinstance(r, AppException)]
    assert len(conflicts) == 1 and conflicts[0].status_code == 409, outcomes
    result = next(r for r in outcomes if not isinstance(r, BaseException))
    assert result.academic_records_created == result.graduated_count == 1
    with pytest.raises(AppException) as repeated:
        await promotions.confirm(*args, body, None)
    assert repeated.value.status_code == 409
    async with mysql_conn.cursor() as cur:
        await cur.execute("SELECT year FROM academic_years WHERE status='ACTIVE'")
        assert (await cur.fetchone())[0] == 2027
        await cur.execute(
            "SELECT retention_until=DATE_ADD(graduated_at,INTERVAL 2 YEAR) FROM students WHERE student_id=%s",
            (graduate,),
        )
        assert (await cur.fetchone())[0] == 1
        await cur.execute("SELECT COUNT(*) FROM student_certification_snapshots WHERE finalized_at IS NOT NULL")
        assert (await cur.fetchone())[0] == 1
        await cur.execute("SELECT permission_code FROM teacher_delegated_permissions")
        assert (await cur.fetchone())[0] == "EXCEL_UPLOAD"
        await cur.execute("SELECT COUNT(*) FROM notifications WHERE category='PROMOTION'")
        assert (await cur.fetchone())[0] == 1
