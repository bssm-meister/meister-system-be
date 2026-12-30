from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from core.authorization import get_current_user
from core.database import get_db, get_redis
from core.exceptions import AppException
from main import app
from services import criteria_item_deactivation as service


def db(status="ACTIVE", active=True):
    conn, cur = MagicMock(), MagicMock()
    conn.autocommit, conn.commit, conn.rollback = AsyncMock(), AsyncMock(), AsyncMock()
    cur.execute = AsyncMock()
    cur.fetchone = AsyncMock(side_effect=[{"year_id":1},{"status":status},{"is_active":active}])
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)
    return conn, cur


@pytest.mark.parametrize("active",[True,False,None])
async def test_only_deactivates_and_keeps_previous_state_in_audit(monkeypatch,active):
    conn, cur = db(active=active)
    audit=AsyncMock()
    monkeypatch.setattr(service,"record_audit_log",audit)
    result=await service.deactivate_criteria_item(conn,SimpleNamespace(),5,"127.0.0.1")
    assert result.is_deleted and result.deleted_at.utcoffset().total_seconds()==32400
    assert not any("DELETE FROM" in call.args[0] for call in cur.execute.await_args_list)
    assert audit.await_args.kwargs["details"]["previous_is_active"]==active
    conn.commit.assert_awaited_once()


@pytest.mark.security
@pytest.mark.parametrize("reason",["closed","audit"])
async def test_closed_year_and_audit_failure_roll_back(monkeypatch,reason):
    conn,_=db(status="CLOSED" if reason=="closed" else "ACTIVE")
    monkeypatch.setattr(service,"record_audit_log",AsyncMock(side_effect=RuntimeError("audit failed")))
    with pytest.raises((AppException,RuntimeError)):
        await service.deactivate_criteria_item(conn,SimpleNamespace(),5,None)
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


@pytest.mark.security
@pytest.mark.parametrize("role",["student","teacher"])
async def test_admin_only(monkeypatch,redis_wrapper,role):
    monkeypatch.setitem(app.dependency_overrides,get_current_user,lambda:SimpleNamespace(uuid="u",role=role))
    monkeypatch.setitem(app.dependency_overrides,get_db,lambda:MagicMock())
    monkeypatch.setitem(app.dependency_overrides,get_redis,lambda:redis_wrapper)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test") as c:
        result=await c.delete("/api/v2/criteria/items/5")
    assert result.status_code==403


async def test_hard_delete_removes_unused_item_and_blocks_if_submissions_exist(monkeypatch):
    conn, cur = MagicMock(), MagicMock()
    conn.autocommit, conn.commit, conn.rollback = AsyncMock(), AsyncMock(), AsyncMock()
    cur.execute = AsyncMock()
    cur.fetchone = AsyncMock(side_effect=[{"year_id": 1}, {"status": "ACTIVE"}, {"is_active": False}, None])
    conn.cursor.return_value.__aenter__ = AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__ = AsyncMock(return_value=False)
    monkeypatch.setattr(service, "record_audit_log", AsyncMock())

    result = await service.deactivate_criteria_item(conn, SimpleNamespace(), 5, "127.0.0.1", hard=True)
    assert result.is_deleted
    assert any("DELETE FROM evaluation_items" in call.args[0] for call in cur.execute.await_args_list)
    conn.commit.assert_awaited_once()

    # 제출 실적이 존재하면 409 CONFLICT
    cur.fetchone = AsyncMock(side_effect=[{"year_id": 1}, {"status": "ACTIVE"}, {"is_active": False}, {"1": 1}])
    with pytest.raises(AppException) as err:
        await service.deactivate_criteria_item(conn, SimpleNamespace(), 5, "127.0.0.1", hard=True)
    assert err.value.status_code == 409


def test_job_basic_cumulative_picks_best_self_eval_grade_round():
    from services.calculator import calculate_cumulative_certification

    areas = [{"area_id": 1, "name": "직업기초능력", "max_score": 40}]
    subs = [
        # 1학년: 5 + 3 + 4 + 3 = 15점
        {"item_id": 10, "item_name": "의사소통능력(국어)", "area_id": 1, "area_name": "직업기초능력", "item_max_score": 5, "scoring_type": 3, "status_code": 7, "granted_score": 5, "activity_year_id": 1, "grade": 1},
        {"item_id": 11, "item_name": "의사소통능력(영어)", "area_id": 1, "area_name": "직업기초능력", "item_max_score": 5, "scoring_type": 3, "status_code": 7, "granted_score": 3, "activity_year_id": 1, "grade": 1},
        {"item_id": 12, "item_name": "수리활용능력", "area_id": 1, "area_name": "직업기초능력", "item_max_score": 5, "scoring_type": 3, "status_code": 7, "granted_score": 4, "activity_year_id": 1, "grade": 1},
        {"item_id": 13, "item_name": "문제해결능력", "area_id": 1, "area_name": "직업기초능력", "item_max_score": 5, "scoring_type": 3, "status_code": 7, "granted_score": 3, "activity_year_id": 1, "grade": 1},
        # 2학년: 4 + 4 + 5 + 5 = 18점 (최우수 회차)
        {"item_id": 10, "item_name": "의사소통능력(국어)", "area_id": 1, "area_name": "직업기초능력", "item_max_score": 5, "scoring_type": 3, "status_code": 7, "granted_score": 4, "activity_year_id": 2, "grade": 2},
        {"item_id": 11, "item_name": "의사소통능력(영어)", "area_id": 1, "area_name": "직업기초능력", "item_max_score": 5, "scoring_type": 3, "status_code": 7, "granted_score": 4, "activity_year_id": 2, "grade": 2},
        {"item_id": 12, "item_name": "수리활용능력", "area_id": 1, "area_name": "직업기초능력", "item_max_score": 5, "scoring_type": 3, "status_code": 7, "granted_score": 5, "activity_year_id": 2, "grade": 2},
        {"item_id": 13, "item_name": "문제해결능력", "area_id": 1, "area_name": "직업기초능력", "item_max_score": 5, "scoring_type": 3, "status_code": 7, "granted_score": 5, "activity_year_id": 2, "grade": 2},
    ]
    res = calculate_cumulative_certification(areas, subs, merits=[], volunteer_records=[])
    assert res["areas"][0]["score"] == 18.0
