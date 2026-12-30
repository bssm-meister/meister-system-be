from asyncmy.cursors import DictCursor

from core.exceptions import AppException, ErrorCode
from services.calculator import calculate_student_certification, resolve_cohort_scoring_policy, round_decimal
from services.thresholds import load_thresholds
from services.volunteer_criteria import read_limits


async def resolve_annual_year(conn, year):
    if year is not None:
        return year
    async with conn.cursor(cursor=DictCursor) as cur:
        await cur.execute("SELECT year FROM academic_years WHERE status='ACTIVE'")
        active = await cur.fetchone()
    if active is None:
        raise AppException(ErrorCode.NOT_FOUND, "활성 학년도를 찾을 수 없습니다.")
    return active["year"]


async def load_annual_status(conn, student_id, year):
    async with conn.cursor(cursor=DictCursor) as cur:
        await cur.execute(
            """SELECT y.year, y.year_id, r.grade, r.class AS class_no, r.number, s.admission_year
            FROM student_academic_records r JOIN academic_years y ON y.year_id=r.year_id
            JOIN students s ON s.student_id=r.student_id
            WHERE r.student_id=%s AND COALESCE(s.is_deleted,FALSE)=FALSE
              AND y.year=%s""",
            (student_id, year),
        )
        record = await cur.fetchone()
        if not record:
            raise AppException(ErrorCode.NOT_FOUND, "해당 학년도의 학생 학적 정보를 찾을 수 없습니다.")
        year_id, grade = record["year_id"], record["grade"]
        await cur.execute(
            """SELECT area_id,name,ratio_pct,max_score FROM certification_areas
            WHERE year_id=%s AND grade=CASE WHEN EXISTS(
                SELECT 1 FROM certification_areas WHERE year_id=%s AND grade=%s
            ) THEN %s ELSE 0 END ORDER BY display_order,area_id""",
            (year_id, year_id, grade, grade),
        )
        areas = await cur.fetchall()
        await cur.execute(
            """SELECT s.status_code,s.granted_score,i.item_id,i.area_id,i.name AS item_name,
                      i.group_id,i.max_score AS item_max_score,i.scoring_type,i.rule_config,
                      i.target_grade,i.max_count_per_year,i.max_score_per_grade,COALESCE(s.activity_year_id,a.year_id) AS activity_year_id
            FROM submissions s JOIN evaluation_items i ON i.item_id=s.item_id
            JOIN certification_areas a ON a.area_id=i.area_id
            WHERE s.student_id=%s AND COALESCE(s.activity_year_id,a.year_id)=%s
              AND COALESCE(s.is_deleted,FALSE)=FALSE""",
            (student_id, year_id),
        )
        submissions = await cur.fetchall()
        await cur.execute(
            """SELECT g.group_id,g.name,g.max_score,g.aggregation_type,g.rule_config
            FROM evaluation_item_groups g JOIN certification_areas a ON a.area_id=g.area_id
            WHERE a.year_id=%s""",
            (year_id,),
        )
        groups = {row["group_id"]: row for row in await cur.fetchall()}
        await cur.execute(
            """SELECT type,points,related_area FROM merits
            WHERE student_id=%s AND year_id=%s AND is_reflected=TRUE AND COALESCE(is_deleted,FALSE)=FALSE""",
            (student_id, year_id),
        )
        merits = await cur.fetchall()
        await cur.execute(
            """SELECT min_total_score,required_min_area_grade,min_achieved_area_count,pass_grades_json
            FROM certification_policies WHERE year_id=%s""",
            (year_id,),
        )
        policy = await cur.fetchone()
        await cur.execute(
            """SELECT COALESCE(SUM(approved_hours),0) AS hours FROM volunteer_records
            WHERE student_id=%s AND year_id=%s AND status='APPROVED'
              AND is_counted_as_volunteer=TRUE AND is_disciplinary=FALSE
              AND COALESCE(is_deleted,FALSE)=FALSE""",
            (student_id, year_id),
        )
        hours = (await cur.fetchone())["hours"]
        has_personality_area = any(str(row.get("name") or "").strip() == "인성/직업의식" for row in areas)
        volunteer_records = None
        attendance_records = None
        if has_personality_area:
            await cur.execute(
                """SELECT location_type,title,activity_content,approved_hours,status,
                          is_counted_as_volunteer,is_disciplinary
                FROM volunteer_records
                WHERE student_id=%s AND year_id=%s AND status='APPROVED'
                  AND is_counted_as_volunteer=TRUE AND is_disciplinary=FALSE
                  AND COALESCE(is_deleted,FALSE)=FALSE""",
                (student_id, year_id),
            )
            volunteer_records = await cur.fetchall()
            await cur.execute(
                """SELECT absence_unexcused,tardy_unexcused,early_leave_unexcused,result_unexcused
                FROM student_attendance WHERE student_id=%s AND year_id=%s
                ORDER BY updated_at DESC, attendance_id DESC LIMIT 1""",
                (student_id, year_id),
            )
            attendance_records = await cur.fetchall()

    thresholds = await load_thresholds(conn, record["year"], grade)
    limits = await read_limits(conn, year_id) if has_personality_area else {}
    cohort_policy = (
        resolve_cohort_scoring_policy(record.get("admission_year"), limits=limits, student_grade=grade)
        if has_personality_area
        else None
    )
    return annual_status(
        record, areas, submissions, merits, policy, groups, hours, thresholds,
        attendance_records=attendance_records,
        volunteer_records=volunteer_records,
        cohort_policy=cohort_policy,
    )


def annual_status(
    record,
    areas,
    submissions,
    merits,
    policy,
    groups,
    hours,
    thresholds,
    *,
    attendance_records=None,
    volunteer_records=None,
    volunteer_max_hours=None,
    cohort_policy=None,
):
    """Shared calculation for an individual student and a prefetched school cohort."""
    grade = record["grade"]
    ratios = {row["area_id"]: float(row["ratio_pct"] or 0) for row in areas}
    has_personality_area = any(str(row.get("name") or "").strip() == "인성/직업의식" for row in areas)
    result = calculate_student_certification(
        areas, [row for row in submissions if row["area_id"] in ratios], merits,
        policy=policy, item_groups=groups, student_grade=grade,
        admission_year=record.get("admission_year"),
        cohort_policy=cohort_policy,
        thresholds_by_area={row["area_id"]: row for row in thresholds}, strict_thresholds=True,
        volunteer_hours=hours if has_personality_area else None,
        volunteer_records=volunteer_records if has_personality_area else None,
        volunteer_max_hours=volunteer_max_hours,
        attendance_records=attendance_records if has_personality_area else None,
        apply_operating_plan_personality_rules=has_personality_area,
    )
    return {
        "year": record["year"], "grade": grade, "class_no": record["class_no"], "number": record["number"],
        "total_score": result["totalScore"],
        "max_possible_score": round_decimal(sum(row["max_score"] for row in areas), 2),
        "cert_status": {
            "인증 가능": "달성", "보완 필요": "미달성", "검토중": "검토중",
        }[result["certStatus"]],
        "is_all_s": result["isAllS"], "can_print_evaluation": result["canPrintEvaluation"],
        "unmet_areas": [row["area"] for row in result["unmetAreas"]],
        "pending_count": result["pendingCount"], "merit_total": result["activeMerits"],
        "demerit_total": -result["activeDemerits"] if result["activeDemerits"] else 0.0, "net_point_total": result["pointTotal"],
        "volunteer_hours": round_decimal(hours, 2),
        "net_demerits": result["netDemerits"],
        "areas": [
            {"area_id": row["areaId"], "name": row["area"], "ratio": ratios[row["areaId"]],
             "score": row["score"], "max_score": row["maxScore"], "grade": row["grade"], "status": row["status"],
             "pending_count": row["pendingCount"]}
            for row in result["areas"]
        ],
    }
