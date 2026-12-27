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
