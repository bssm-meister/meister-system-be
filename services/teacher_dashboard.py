from asyncmy.cursors import DictCursor

from services.calculator import round_decimal
from services.school_stats import cohort


async def dashboard_metrics(conn, ay, scope):
    grade, class_no = scope["grade"], scope["class_no"]
    year_id = ay["year_id"]
    async with conn.cursor(cursor=DictCursor) as cur:
        await cur.execute(
            """WITH roster AS (
                SELECT r.student_id FROM student_academic_records r
                JOIN students s ON s.student_id=r.student_id JOIN users u ON u.uuid=s.uuid
                WHERE r.year_id=%s AND COALESCE(s.is_deleted,FALSE)=FALSE AND u.is_deleted=FALSE
                  AND (%s IS NULL OR r.grade=%s) AND (%s IS NULL OR r.class=%s)
            ), submission_counts AS (
                SELECT s.student_id,
                    SUM(CASE WHEN s.status_code IN (1,2) THEN 1 ELSE 0 END) AS pending,
                    SUM(CASE WHEN s.status_code=6 THEN 1 ELSE 0 END) AS appeals
                FROM submissions s JOIN roster r ON r.student_id=s.student_id
                JOIN evaluation_items i ON i.item_id=s.item_id JOIN certification_areas a ON a.area_id=i.area_id
                WHERE COALESCE(s.activity_year_id,a.year_id)=%s AND COALESCE(s.is_deleted,FALSE)=FALSE
                GROUP BY s.student_id
            ), plans AS (
                SELECT p.student_id,COUNT(*) AS pending FROM volunteer_plans p JOIN roster r USING(student_id)
                WHERE p.year_id=%s AND p.status='SUBMITTED' AND COALESCE(p.is_deleted,FALSE)=FALSE GROUP BY p.student_id
            ), records AS (
                SELECT v.student_id,COUNT(*) AS pending FROM volunteer_records v JOIN roster r USING(student_id)
                WHERE v.year_id=%s AND v.status='SUBMITTED' AND COALESCE(v.is_deleted,FALSE)=FALSE GROUP BY v.student_id
            )
            SELECT r.student_id,COALESCE(s.pending,0) AS pending_submissions_count,
                COALESCE(s.appeals,0) AS appeals_count,COALESCE(p.pending,0) AS pending_volunteer_plans_count,
                COALESCE(v.pending,0) AS pending_volunteer_records_count
            FROM roster r LEFT JOIN submission_counts s USING(student_id)
            LEFT JOIN plans p USING(student_id) LEFT JOIN records v USING(student_id)""",
            (year_id, grade, grade, class_no, class_no, year_id, year_id, year_id),
        )
        roster = await cur.fetchall()
        await cur.execute(
            """SELECT MIN(threshold_points) AS points FROM merit_alert_thresholds
            WHERE year_id=%s AND is_active=TRUE""",
            (year_id,),
        )
        threshold = (await cur.fetchone())["points"]
        statuses = {
            row["student_id"]: row for row in await cohort(conn, cur, ay, grade, class_no)
        } if roster else {}
    roster = [row for row in roster if row["student_id"] in statuses]

    counts = {field: sum(int(row[field]) for row in roster) for field in (
        "pending_submissions_count", "appeals_count", "pending_volunteer_plans_count",
        "pending_volunteer_records_count",
    )}
    achieved, alerts = 0, 0
    for row in roster:
        status = statuses[row["student_id"]]
        achieved += status["cert_status"] == "달성"
        alerts += threshold is not None and max(0.0, -status["net_point_total"]) >= threshold
    return {
        "academic_year": ay["year"], **counts,
        "threshold_alert_students_count": alerts,
        "class_achievement_rate": round_decimal(100 * achieved / len(roster), 1) if roster else 0.0,
    }
