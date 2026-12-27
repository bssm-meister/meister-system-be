from collections import defaultdict

from asyncmy.cursors import DictCursor

from services.calculator import calculate_student_certification


async def monthly_evaluations(conn, year, month, class_no):
    async with conn.cursor(cursor=DictCursor) as cur:
        await cur.execute(
            """SELECT s.student_id,s.name,r.class AS class_no,r.number
            FROM students s JOIN users u ON u.uuid=s.uuid
            JOIN student_academic_records r ON r.student_id=s.student_id
            WHERE r.year_id=%s AND r.grade=3 AND (%s IS NULL OR r.class=%s)
            AND r.record_status NOT IN ('TRANSFERRED_OUT','DROPPED_OUT','LEAVE')
            AND COALESCE(s.is_deleted,FALSE)=FALSE AND u.is_deleted=FALSE
            AND (s.retention_until IS NULL OR s.retention_until>=CURDATE())
            ORDER BY r.class,r.number,s.student_id""",
            (year["year_id"], class_no, class_no),
        )
        students = await cur.fetchall()
        await cur.execute(
            "SELECT is_closed FROM monthly_evaluation_closures WHERE year_id=%s AND grade=3 AND eval_month=%s",
            (year["year_id"], month),
        )
        closure = await cur.fetchone()
        await cur.execute(
            """SELECT area_id,name,max_score FROM certification_areas WHERE year_id=%s
            AND grade=CASE WHEN EXISTS (SELECT 1 FROM certification_areas WHERE year_id=%s AND grade=3)
            THEN 3 ELSE 0 END ORDER BY display_order,area_id""",
            (year["year_id"], year["year_id"]),
        )
        areas = await cur.fetchall()
        await cur.execute(
            """SELECT g.group_id,g.name,g.max_score,g.aggregation_type,g.rule_config
            FROM evaluation_item_groups g JOIN certification_areas a ON a.area_id=g.area_id
            WHERE a.year_id=%s""", (year["year_id"],),
        )
        groups = {row["group_id"]: row for row in await cur.fetchall()}
        await cur.execute(
            """SELECT b.student_id,b.status_code,b.granted_score,i.item_id,i.area_id,i.name AS item_name,
            i.group_id,i.max_score AS item_max_score,i.scoring_type,i.rule_config,i.target_grade,
            i.max_count_per_year,i.max_score_per_grade,COALESCE(b.activity_year_id,a.year_id) AS activity_year_id
            FROM submissions b JOIN evaluation_items i ON i.item_id=b.item_id
            JOIN certification_areas a ON a.area_id=i.area_id
            JOIN student_academic_records r ON r.student_id=b.student_id AND r.year_id=%s AND r.grade=3
            WHERE COALESCE(b.activity_year_id,a.year_id)=%s AND MONTH(b.activity_date)=%s
            AND (%s IS NULL OR r.class=%s) AND COALESCE(b.is_deleted,FALSE)=FALSE
            ORDER BY b.submission_id""",
            (year["year_id"], year["year_id"], month, class_no, class_no),
        )
        submissions = defaultdict(list)
        for row in await cur.fetchall():
            submissions[row["student_id"]].append(row)
    items = []
    for student in students:
        rows = submissions[student["student_id"]]
        approved = any(row["status_code"] in (3, 7, 8) for row in rows)
        pending = any(row["status_code"] in (1, 2, 6) for row in rows)
        calculated = calculate_student_certification(areas, rows, [], item_groups=groups, student_grade=3)
        items.append({**student, "evaluation_status": "COMPLETED" if approved and not pending else "PENDING",
                      "score": calculated["totalScore"]})
    completed = sum(item["evaluation_status"] == "COMPLETED" for item in items)
    return {"academic_year": year["year"], "grade": 3, "evaluation_month": month,
            "is_closed": bool(closure and closure["is_closed"]), "total_students": len(items),
            "evaluated_count": completed, "pending_count": len(items) - completed, "items": items}
