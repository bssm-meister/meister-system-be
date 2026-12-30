from datetime import datetime

from asyncmy.cursors import DictCursor

from core.audit import record_audit_log
from core.database import restore_autocommit_or_close, rollback_or_close
from core.pagination import build_page_metadata
from core.security import get_client_ip
from schemas.common import KST
from schemas.submission_list import StudentSubmissionRow, SubmissionListRow


async def list_submissions(conn, actor, student_id, year, area_id, status_code, page, size, request, *,
                           student_view=False):
    params = (actor.teachers_id, datetime.now(KST).date(), student_id, student_id, year, year, area_id, area_id, status_code, status_code,
              actor.role, actor.role, actor.student_id, actor.role, not student_view, actor.uuid)
    await conn.autocommit(False)
    try:
        async with conn.cursor(cursor=DictCursor) as cur:
            await cur.execute(
                """SELECT COUNT(*) AS total
                FROM submissions s JOIN students st ON st.student_id=s.student_id
                JOIN users u ON u.uuid=st.uuid
                JOIN evaluation_items i ON i.item_id=s.item_id
                JOIN certification_areas a ON a.area_id=i.area_id
                JOIN academic_years y ON y.year_id=COALESCE(s.activity_year_id,a.year_id)
                JOIN submissions_status ss ON ss.status_code=s.status_code
                LEFT JOIN student_academic_records sar ON sar.student_id=s.student_id AND sar.year_id=y.year_id
                LEFT JOIN teacher_yearly_assignments tya ON tya.teacher_id=%s AND tya.year_id=y.year_id
                    AND tya.is_active=TRUE
                WHERE COALESCE(s.is_deleted,FALSE)=FALSE AND COALESCE(st.is_deleted,FALSE)=FALSE
                AND u.is_deleted=FALSE AND (st.retention_until IS NULL OR st.retention_until >= %s)
                AND (%s IS NULL OR s.student_id=%s) AND (%s IS NULL OR y.year=%s)
                AND (%s IS NULL OR a.area_id=%s) AND (%s IS NULL OR s.status_code=%s)
                AND (%s='admin' OR (%s='student' AND s.student_id=%s) OR (%s='teacher' AND (
                    (tya.position IN ('정담임','부담임') AND tya.grade=sar.grade AND tya.`class`=sar.`class`)
                    OR (%s AND s.data_source='TEACHER_DIRECT' AND s.registered_by_uuid=%s))))""", params,
            )
            total = int((await cur.fetchone())["total"])
            await cur.execute(
                """SELECT s.submission_id,s.student_id,st.name AS student_name,
                sar.grade*1000+sar.`class`*100+sar.number AS student_number,a.name AS area_name,i.name AS item_name,
                s.detail,s.achieved_value,s.activity_date,ss.description AS status,s.status_code,s.approval_stage,s.granted_score,
                s.reviewed_at,
                COALESCE(art.name, rt.name, rgt.name,
                    CASE WHEN s.status_code IN (3,4,5,7,8) AND (s.reviewed_at IS NOT NULL OR s.registered_by_uuid IS NOT NULL) THEN '관리자' ELSE NULL END
                ) AS reviewer_name,
                s.version,s.created_at,i.item_id,a.area_id
                FROM submissions s JOIN students st ON st.student_id=s.student_id
                JOIN users u ON u.uuid=st.uuid
                JOIN evaluation_items i ON i.item_id=s.item_id
                JOIN certification_areas a ON a.area_id=i.area_id
                JOIN academic_years y ON y.year_id=COALESCE(s.activity_year_id,a.year_id)
                JOIN submissions_status ss ON ss.status_code=s.status_code
                LEFT JOIN student_academic_records sar ON sar.student_id=s.student_id AND sar.year_id=y.year_id
                LEFT JOIN teacher_yearly_assignments tya ON tya.teacher_id=%s AND tya.year_id=y.year_id
                    AND tya.is_active=TRUE
                LEFT JOIN teachers rt ON rt.teachers_id=s.reviewer_id
                LEFT JOIN teachers art ON art.teachers_id=s.appeal_reviewer_id
                LEFT JOIN teachers rgt ON rgt.uuid=s.registered_by_uuid
                WHERE COALESCE(s.is_deleted,FALSE)=FALSE AND COALESCE(st.is_deleted,FALSE)=FALSE
                AND u.is_deleted=FALSE AND (st.retention_until IS NULL OR st.retention_until >= %s)
                AND (%s IS NULL OR s.student_id=%s) AND (%s IS NULL OR y.year=%s)
                AND (%s IS NULL OR a.area_id=%s) AND (%s IS NULL OR s.status_code=%s)
                AND (%s='admin' OR (%s='student' AND s.student_id=%s) OR (%s='teacher' AND (
                    (tya.position IN ('정담임','부담임') AND tya.grade=sar.grade AND tya.`class`=sar.`class`)
                    OR (%s AND s.data_source='TEACHER_DIRECT' AND s.registered_by_uuid=%s))))
                ORDER BY s.submission_id DESC LIMIT %s OFFSET %s""", (*params, size, (page-1)*size),
            )
            row_schema = StudentSubmissionRow if student_view else SubmissionListRow
            rows = [row_schema(**row) for row in await cur.fetchall()]
        await record_audit_log(
            conn, actor=actor, action_type="SUBMISSION_LIST_READ", target_type="submissions",
            target_id=student_id, ip_address=get_client_ip(request),
            details={"year": year, "area_id": area_id, "status_code": status_code, "page": page,
                     "size": size, "returned_count": len(rows)}, raise_on_error=True,
        )
        await conn.commit()
        return rows, build_page_metadata(page, size, total)
    except BaseException:
        await rollback_or_close(conn)
        raise
    finally:
        await restore_autocommit_or_close(conn)
