from asyncmy.cursors import DictCursor

from core.exceptions import AppException, ErrorCode
from services.calculator import calculate_cumulative_certification, resolve_cohort_scoring_policy
from services.student_annual_status import load_annual_status
from services.thresholds import load_thresholds
from services.volunteer_criteria import goal_for_grade, read_limits


async def cumulative_record(conn, student_id, *, through_year=None):
    async with conn.cursor(cursor=DictCursor) as cur:
        await cur.execute(
            """SELECT r.grade,r.class AS class_no,r.number,y.year,y.year_id,s.name,s.admission_year
            FROM student_academic_records r JOIN academic_years y ON y.year_id=r.year_id
            JOIN students s ON s.student_id=r.student_id JOIN users u ON u.uuid=s.uuid
            WHERE r.student_id=%s AND COALESCE(s.is_deleted,FALSE)=FALSE AND u.is_deleted=FALSE
              AND (s.retention_until IS NULL OR s.retention_until>=CURDATE())
              AND (%s IS NULL OR y.year<=%s)
              AND r.record_status NOT IN ('TRANSFERRED_OUT','DROPPED_OUT','LEAVE')
            ORDER BY y.year DESC LIMIT 3""", (student_id, through_year, through_year),
        )
        records = await cur.fetchall()
    if not records:
        raise AppException(ErrorCode.NOT_FOUND)
    return records


async def load_cumulative_status(conn, student_id, records, *, include_yearly_summary=True):
    reference = records[0]
    year_ids = tuple(row["year_id"] for row in records)
    # At most three academic years; repeat the last bind to keep statement text constant.
    scope = (*year_ids, *((year_ids[-1],) * (3 - len(year_ids))))
    async with conn.cursor(cursor=DictCursor) as cur:
        await cur.execute(
            """SELECT area_id,name,max_score FROM certification_areas
            WHERE year_id=%s AND grade=0 ORDER BY display_order,area_id""", (reference["year_id"],),
        )
        areas = await cur.fetchall()
        if len(areas) != 5:
            raise AppException(ErrorCode.CONFLICT, "기준 학년도의 공통 5영역을 확인하세요.")
        await cur.execute(
            """SELECT s.status_code,s.granted_score,i.item_id,i.name AS item_name,i.area_id,
               a.name AS area_name,i.group_id,g.name AS group_name,i.max_score AS item_max_score,
               i.scoring_type,i.rule_config,i.max_count_per_year,i.max_score_per_grade,
               COALESCE(s.activity_year_id,a.year_id) AS activity_year_id,s.activity_grade AS grade
            FROM submissions s JOIN evaluation_items i ON i.item_id=s.item_id
            JOIN certification_areas a ON a.area_id=i.area_id
            LEFT JOIN evaluation_item_groups g ON g.group_id=i.group_id
            WHERE s.student_id=%s AND COALESCE(s.activity_year_id,a.year_id) IN (%s,%s,%s)
              AND COALESCE(s.is_deleted,FALSE)=FALSE ORDER BY s.submission_id""",
            (student_id, *scope),
        )
        submissions = await cur.fetchall()
        await cur.execute(
            """SELECT g.group_id,g.area_id,a.name AS area_name,g.name,g.max_score,g.aggregation_type,g.rule_config
            FROM evaluation_item_groups g JOIN certification_areas a ON a.area_id=g.area_id
            WHERE a.year_id=%s AND a.grade=0""", (reference["year_id"],),
        )
        groups = {row["group_id"]: row for row in await cur.fetchall()}
        await cur.execute(
            """SELECT m.type,m.points,m.related_area,m.year_id,COALESCE(m.grade,r.grade) AS grade
            FROM merits m
            LEFT JOIN student_academic_records r ON r.student_id=m.student_id AND r.year_id=m.year_id
            WHERE m.student_id=%s AND m.year_id IN (%s,%s,%s)
              AND m.is_reflected=TRUE AND COALESCE(m.is_deleted,FALSE)=FALSE""",
            (student_id, *scope),
        )
        merits = await cur.fetchall()
        await cur.execute(
            """SELECT status,approved_hours,is_counted_as_volunteer,is_disciplinary,
                      location_type,title,activity_content
            FROM volunteer_records WHERE student_id=%s AND year_id IN (%s,%s,%s)
            AND status='APPROVED' AND COALESCE(is_deleted,FALSE)=FALSE""",
            (student_id, *scope),
        )
        volunteer = await cur.fetchall()
        await cur.execute(
            """SELECT min_total_score,required_min_area_grade,min_achieved_area_count,pass_grades_json
            FROM certification_policies WHERE year_id=%s""", (reference["year_id"],),
        )
        policy = await cur.fetchone()
        has_personality_area = any(str(row.get("name") or "").strip() == "인성/직업의식" for row in areas)
        attendance_records = None
        if has_personality_area:
            await cur.execute(
                """SELECT year_id,absence_unexcused,tardy_unexcused,early_leave_unexcused,result_unexcused
                FROM student_attendance WHERE student_id=%s AND year_id IN (%s,%s,%s)
                ORDER BY year_id, updated_at DESC, attendance_id DESC""",
                (student_id, *scope),
            )
            seen_years: set[int] = set()
            attendance_records = []
            for row in await cur.fetchall():
                yid = row.get("year_id")
                if yid not in seen_years:
                    seen_years.add(yid)
                    attendance_records.append(row)
    thresholds = await load_thresholds(conn, reference["year"], 0)
    limits = await read_limits(conn, reference["year_id"])
    ref_grade = reference.get("grade")
    admission_year = reference.get("admission_year")
    cohort_policy = (
        resolve_cohort_scoring_policy(admission_year, limits=limits, student_grade=ref_grade)
        if has_personality_area
        else None
    )
    result = calculate_cumulative_certification(
        areas, submissions, merits, volunteer, policy=policy, item_groups=groups, strict_thresholds=True,
        thresholds_by_area={row["area_id"]: row for row in thresholds},
        required_volunteer_hours=goal_for_grade(limits, ref_grade),
        student_grade=ref_grade,
        admission_year=admission_year,
        cohort_policy=cohort_policy,
        attendance_records=attendance_records,
        apply_operating_plan_personality_rules=has_personality_area,
    )
    yearly = []
    if include_yearly_summary:
        for record in reversed(records):
            annual = await load_annual_status(conn, student_id, record["year"])
            yearly.append({"grade": record["grade"], "year": record["year"],
                           "score": annual["total_score"], "status": annual["cert_status"]})
    return {
        "student_id": student_id, "name": reference["name"],
        "student_number": reference["grade"] * 1000 + reference["class_no"] * 100 + reference["number"],
        "target_graduation_year": reference["year"] + 3 - reference["grade"],
        "cumulative_score": result["totalScore"], "graduation_cert_eligible": result["graduationCertEligible"],
        "volunteer_requirement": {"required_hours": result["requiredVolunteerHours"],
                                  "completed_hours": result["cumulativeVolunteerHours"],
                                  "is_satisfied": result["volunteerRequirementMet"]},
        "demerit_requirement": {"active_demerits": result["activeDemerits"],
                                "is_cleared": result["demeritRequirementMet"]},
        "yearly_summary": yearly,
        "area_cumulative": [{"area_name": row["area"], "total_score": row["score"],
                             "max_score": row["maxScore"], "grade": row["grade"]} for row in result["areas"]],
    }
