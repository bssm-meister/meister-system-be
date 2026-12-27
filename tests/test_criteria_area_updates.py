from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from core.exceptions import AppException, ErrorCode
from schemas.criteria_area_updates import AreaUpdate
from services import criteria_area_updates as service


def db(merits=0):
    conn,cur=MagicMock(),MagicMock()
    conn.autocommit,conn.commit,conn.rollback=AsyncMock(),AsyncMock(),AsyncMock()
    cur.execute=AsyncMock()
    cur.fetchone=AsyncMock(side_effect=[{"year_id":1,"grade":0},{"year":2026,"status":"GRACE_PERIOD"},{"total":merits}])
    cur.fetchall=AsyncMock(return_value=[{"area_id":i,"name":str(i),"ratio_pct":Decimal(r),"max_score":Decimal(r*9),
        "display_order":i,"description":None} for i,r in enumerate([10,30,20,20,20],1)])
    conn.cursor.return_value.__aenter__=AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__=AsyncMock(return_value=False)
    return conn,cur


@pytest.mark.parametrize("body",[{"weight":10},{"ratio":10},{"weight":10,"ratio":10}])
async def test_contract_and_openapi_percent_aliases_match(monkeypatch,body):
    conn,_=db()
    audit=AsyncMock()
    monkeypatch.setattr(service,"record_audit_log",audit)
    result=await service.update_area(conn,SimpleNamespace(),1,AreaUpdate(**body,description="설명"),"127.0.0.1")
    assert result.weight==result.ratio==10 and result.description=="설명"
    assert audit.await_args.kwargs["details"]["previous"]["description"] is None
    assert audit.await_args.kwargs["details"]["updated"]["description"] == "설명"
    conn.commit.assert_awaited_once()


@pytest.mark.parametrize("body",[{}, {"weight":10,"ratio":20}, {"name":None}, {"weight":None}, {"max_score":-1}])
def test_conflicting_or_empty_patch_is_rejected(body):
    with pytest.raises(ValidationError):
        AreaUpdate(**body)


@pytest.mark.security
@pytest.mark.parametrize("body",[{"weight":20},{"max_score":95}])
async def test_official_totals_cannot_be_broken(body):
    conn,_=db()
    with pytest.raises(AppException) as exc:
        await service.update_area(conn,SimpleNamespace(),1,AreaUpdate(**body),None)
    assert exc.value.error_code==ErrorCode.VALIDATION_ERROR
    conn.commit.assert_not_awaited()


@pytest.mark.security
async def test_merit_name_mapping_is_not_silently_lost():
    conn,_=db(merits=1)
    with pytest.raises(AppException) as exc:
        await service.update_area(conn,SimpleNamespace(),1,AreaUpdate(name="새 이름"),None)
    assert exc.value.error_code==ErrorCode.CONFLICT
    conn.commit.assert_not_awaited()


@pytest.mark.security
async def test_audit_failure_rolls_back_description(monkeypatch):
    conn,_=db()
    monkeypatch.setattr(service,"record_audit_log",AsyncMock(side_effect=RuntimeError("audit failed")))
    with pytest.raises(RuntimeError):
        await service.update_area(conn,SimpleNamespace(),1,AreaUpdate(description="설명"),None)
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


def test_area_weight_batch_requires_five_unique_areas_and_total_100():
    from schemas.criteria_area_updates import AreaWeightBatch

    with pytest.raises(ValidationError):
        AreaWeightBatch(areas=[{"area_id": 1, "weight": 20}] * 5)
    with pytest.raises(ValidationError):
        AreaWeightBatch(areas=[{"area_id": i, "weight": 10} for i in range(1, 6)])
    valid = AreaWeightBatch(areas=[{"area_id": i, "weight": 20} for i in range(1, 6)])
    assert len(valid.areas) == 5


async def test_batch_area_weights_roll_back_when_audit_fails(monkeypatch):
    from schemas.criteria_area_updates import AreaWeightBatch

    conn, cur = db()
    cur.fetchone = AsyncMock(return_value={"year_id": 1, "status": "ACTIVE"})
    body = AreaWeightBatch(areas=[{"area_id": i, "weight": 20} for i in range(1, 6)])
    monkeypatch.setattr(service, "record_audit_log", AsyncMock(side_effect=RuntimeError("audit failed")))
    with pytest.raises(RuntimeError):
        await service.update_area_weights(conn, SimpleNamespace(), 2026, 0, body, None)
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


async def test_official_area_name_cannot_change():
    from services.criteria_seed import OFFICIAL

    conn, cur = db()
    areas = await cur.fetchall()
    areas[0]["name"] = OFFICIAL[0][0]
    areas[0]["max_score"] = Decimal(OFFICIAL[0][2])
    cur.fetchall.return_value = areas
    with pytest.raises(AppException) as exc:
        await service.update_area(conn, SimpleNamespace(), 1, AreaUpdate(name="새 영역"), None)
    assert exc.value.error_code == ErrorCode.CONFLICT
    conn.commit.assert_not_awaited()
