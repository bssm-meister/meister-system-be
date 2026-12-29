from asyncmy.cursors import DictCursor

from core.pagination import build_page_metadata
from services.school_stats import cohort


async def list_class_students(conn, ay, scope, cert_status, search, page, size, sort_by="student_number"):
    grade, class_no = scope["grade"], scope["class_no"]
    async with conn.cursor(cursor=DictCursor) as cur:
        await cur.execute(
            """SELECT s.student_id,s.name,r.grade,r.class AS class_no,r.number
            FROM student_academic_records r JOIN students s ON s.student_id=r.student_id
            JOIN users u ON u.uuid=s.uuid
            WHERE r.year_id=%s AND COALESCE(s.is_deleted,FALSE)=FALSE AND u.is_deleted=FALSE
              AND (%s IS NULL OR r.grade=%s) AND (%s IS NULL OR r.class=%s)
              AND (%s IS NULL OR LOCATE(%s,s.name)>0
                OR LOCATE(%s,CAST(r.grade*1000+r.class*100+r.number AS CHAR))>0)
            ORDER BY r.grade,r.class,r.number,s.student_id""",
            (ay["year_id"], grade, grade, class_no, class_no, search, search, search),
        )
        roster = await cur.fetchall()
        statuses = {
            row["student_id"]: row for row in await cohort(conn, cur, ay, grade, class_no)
        } if roster else {}
    roster = [row for row in roster if row["student_id"] in statuses]

    offset = (page - 1) * size
    status_filter = {"미달": "미달성", "심사진행중": "검토중"}.get(cert_status, cert_status)
    needs_full_eval = bool(status_filter) or sort_by != "student_number"
    candidates = roster if needs_full_eval else roster[offset:offset + size]
    rows = []
    for student in candidates:
        annual = statuses[student["student_id"]]
        if status_filter is not None and annual["cert_status"] != status_filter:
            continue
        rows.append({
            **student, "total_score": annual["total_score"], "cert_status": annual["cert_status"],
            "pending_submissions": annual["pending_count"],
            "net_demerit": max(0.0, -annual["net_point_total"]), "volunteer_hours": annual["volunteer_hours"],
        })
    if sort_by == "score_desc":
        rows.sort(
            key=lambda r: (
                -float(r["total_score"]),
                r.get("grade", 0),
                r.get("class_no", 0),
                r.get("number", 0),
                r["student_id"],
            )
        )
    elif sort_by == "score_asc":
        rows.sort(
            key=lambda r: (
                float(r["total_score"]),
                r.get("grade", 0),
                r.get("class_no", 0),
                r.get("number", 0),
                r["student_id"],
            )
        )
    if needs_full_eval:
        return rows[offset:offset + size], build_page_metadata(page, size, len(rows))
    return rows, build_page_metadata(page, size, len(roster))
