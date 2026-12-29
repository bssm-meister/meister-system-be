from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.exceptions import AppException, ErrorCode
from services import submission_deletion as service


def db(status=1, source="STUDENT_SUBMISSION", grantor=False):
    conn,cur=MagicMock(),MagicMock(rowcount=1)
    conn.autocommit,conn.commit,conn.rollback=AsyncMock(),AsyncMock(),AsyncMock()
    cur.execute=AsyncMock()
    row={"student_id":1,"status_code":status,"granted_score":40,"version":2,"activity_grade":2,
         "activity_date":None,"data_source":source,"registered_by_uuid":"owner"}
    cur.fetchone=AsyncMock(side_effect=[{"year_id":1},{"status":"GRACE_PERIOD"},row,row,{"is_deleted":grantor}])
    conn.cursor.return_value.__aenter__=AsyncMock(return_value=cur)
    conn.cursor.return_value.__aexit__=AsyncMock(return_value=False)
    return conn,cur


@pytest.mark.parametrize("status",[1,4,5])
async def test_student_soft_delete_keeps_evidence_and_logs(monkeypatch,status):
    conn,cur=db(status=status)
    audit=AsyncMock()
    monkeypatch.setattr(service,"record_audit_log",audit)
    await service.delete_submission(conn,SimpleNamespace(uuid="u",role="student",student_id=1),5,2,None)
    sql, params = next(call.args for call in cur.execute.await_args_list
                       if "FROM submissions s JOIN students" in call.args[0])
    assert "JOIN users u ON u.uuid=st.uuid" in sql and "u.is_deleted=FALSE" in sql
    assert "st.retention_until >= %s" in sql and "FOR UPDATE" in sql
    assert sql.count("%s") == len(params)
    assert any("is_deleted=TRUE,version=version+1" in call.args[0] for call in cur.execute.await_args_list)
    assert not any("DELETE FROM" in call.args[0] for call in cur.execute.await_args_list)
    assert audit.await_args.kwargs["details"]["version"]==3
    conn.commit.assert_awaited_once()


@pytest.mark.security
@pytest.mark.parametrize("retired",[False,None,True])
async def test_direct_grant_admin_handover(monkeypatch,retired):
    conn,_=db(status=3,source="TEACHER_DIRECT",grantor=retired)
    monkeypatch.setattr(service,"record_audit_log",AsyncMock())
    call=service.delete_submission(conn,SimpleNamespace(uuid="a",role="admin"),5,2,None)
    if retired:
        await call
        conn.commit.assert_awaited_once()
    else:
        with pytest.raises(AppException) as exc:
            await call
        assert exc.value.error_code==ErrorCode.FORBIDDEN
        conn.commit.assert_not_awaited()


@pytest.mark.security
@pytest.mark.parametrize("status",[2,3,6,7,8])
async def test_non_deletable_student_states_are_rejected(status):
    conn,_=db(status=status)
    with pytest.raises(AppException):
        await service.delete_submission(conn,SimpleNamespace(uuid="u",role="student",student_id=1),5,2,None)
    conn.commit.assert_not_awaited()


@pytest.mark.security
async def test_other_students_are_rejected():
    conn,_=db()
    with pytest.raises(AppException) as exc:
        await service.delete_submission(conn,SimpleNamespace(uuid="u",role="student",student_id=2),5,2,None)
    assert exc.value.error_code==ErrorCode.FORBIDDEN
    conn.commit.assert_not_awaited()


@pytest.mark.security
async def test_audit_failure_rolls_back_delete(monkeypatch):
    conn,_=db()
    monkeypatch.setattr(service,"record_audit_log",AsyncMock(side_effect=RuntimeError("audit failed")))
    with pytest.raises(RuntimeError):
        await service.delete_submission(conn,SimpleNamespace(uuid="u",role="student",student_id=1),5,2,None)
    conn.rollback.assert_awaited_once()
    conn.commit.assert_not_awaited()


@pytest.mark.security
async def test_student_cannot_delete_rejected_direct_grant():
    conn, _ = db(status=4, source="TEACHER_DIRECT")
    with pytest.raises(AppException) as error:
        await service.delete_submission(conn, SimpleNamespace(uuid="u", role="student", student_id=1), 5, 2, None)
    assert error.value.error_code == ErrorCode.FORBIDDEN
    conn.commit.assert_not_awaited()
