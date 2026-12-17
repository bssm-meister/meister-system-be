"""Freeze the admission cohort's cumulative result at graduation."""

import json

from core.exceptions import AppException, ErrorCode
from services.calculator import calculate_cumulative_certification


def certification_grade(result):
    if not result["graduationCertEligible"]:
        return "미달성"
    grades = {area["grade"] for area in result["areas"]}
    return next(grade for grade in ("미달성", "B", "A", "S") if grade in grades)


async def save_graduation(cur, student_id, actor_uuid, target_year):
    await cur.execute(
        """SELECT snapshot_id, finalized_at FROM student_certification_snapshots
        WHERE student_id=%s AND snapshot_type='GRADUATION_FINAL' FOR UPDATE""",
        (student_id,),
    )
    existing = await cur.fetchone()
    if existing and existing["finalized_at"]:
        return
    await cur.execute(
        """SELECT y.year_id, y.year, p.min_total_score,p.min_achieved_area_count,
        p.required_min_area_grade,p.pass_grades_json FROM students s
        JOIN academic_years y ON y.year=s.admission_year JOIN certification_policies p ON p.year_id=y.year_id
        WHERE s.student_id=%s FOR SHARE""",
        (student_id,),
    )
    policy = await cur.fetchone()
    if not policy:
        raise AppException(ErrorCode.CONFLICT, "졸업 대상자의 입학년도 인증 기준을 확인하세요.")
    year_id = policy["year_id"]
    await cur.execute(
        """SELECT a.area_id,a.name,a.max_score,a.ratio_pct,t.s_threshold_pct,t.a_threshold_pct,
        t.b_threshold_pct,t.s_min_score,t.a_min_score,t.b_min_score FROM certification_areas a
        JOIN area_grade_thresholds t ON t.area_id=a.area_id AND t.year_id=a.year_id AND t.grade=0
        WHERE a.year_id=%s AND a.grade=0 ORDER BY a.display_order FOR SHARE""",
        (year_id,),
    )
    areas = await cur.fetchall()
    if len({a["name"] for a in areas}) != 5 or len(areas) != 5:
        raise AppException(ErrorCode.CONFLICT, "졸업 인증 5영역과 공통 급간을 확인하세요.")
    await cur.execute(
        """SELECT g.group_id,g.name,g.max_score,g.aggregation_type,g.rule_config
        FROM evaluation_item_groups g JOIN certification_areas a ON a.area_id=g.area_id
        WHERE a.year_id=%s AND a.grade=0 FOR SHARE""",
        (year_id,),
    )
    groups = {g["group_id"]: g for g in await cur.fetchall()}
    bounds = (student_id, policy["year"], target_year)
    await cur.execute(
        """SELECT s.item_id,COALESCE(s.activity_year_id, a.year_id) AS activity_year_id,
        s.status_code,s.granted_score,i.name AS item_name,
        i.max_score AS item_max_score,i.max_score_per_grade,i.max_count_per_year,i.rule_config,i.scoring_type,
        i.group_id,g.name AS group_name,a.area_id,a.name AS area_name
        FROM submissions s JOIN evaluation_items i ON i.item_id=s.item_id
        JOIN certification_areas a ON a.area_id=i.area_id LEFT JOIN evaluation_item_groups g ON g.group_id=i.group_id
        JOIN academic_years y ON y.year_id=COALESCE(s.activity_year_id,a.year_id)
        WHERE s.student_id=%s AND y.year>=%s AND y.year<%s AND COALESCE(s.is_deleted,FALSE)=FALSE
        ORDER BY y.year,s.submission_id FOR SHARE""",
        bounds,
    )
    submissions = await cur.fetchall()
    await cur.execute(
        """SELECT m.type,m.points,m.related_area FROM merits m
        LEFT JOIN academic_years y ON y.year_id=m.year_id WHERE m.student_id=%s
        AND COALESCE(y.year,YEAR(DATE_SUB(m.occurred_at,INTERVAL 2 MONTH))) BETWEEN %s AND %s-1
        AND m.is_reflected AND COALESCE(m.is_deleted,FALSE)=FALSE FOR SHARE""",
        bounds,
    )
    merits = await cur.fetchall()
    await cur.execute(
        """SELECT v.status,v.approved_hours FROM volunteer_records v
        JOIN academic_years y ON y.year_id=v.year_id WHERE v.student_id=%s AND y.year>=%s AND y.year<%s
        AND v.is_counted_as_volunteer AND NOT v.is_disciplinary AND NOT v.is_deleted FOR SHARE""",
        bounds,
    )
    volunteer_records = await cur.fetchall()
    result = calculate_cumulative_certification(
        areas,
        submissions,
        merits,
        volunteer_records,
        thresholds_by_area={a["area_id"]: a for a in areas},
        policy=policy,
        item_groups=groups,
        strict_thresholds=True,
    )
    if result["pendingCount"] > 0 or any(row["status"] == "SUBMITTED" for row in volunteer_records):
        raise AppException(ErrorCode.CONFLICT, "졸업 대상자의 증빙 및 봉사 실적 심사를 완료하세요.")
    values = (
        year_id,
        result["totalScore"],
        result["graduationCertEligible"],
        certification_grade(result),
        json.dumps(result, ensure_ascii=False, default=str),
        actor_uuid,
        student_id,
    )
    if existing:
        await cur.execute(
            """UPDATE student_certification_snapshots SET policy_year_id=%s,total_score=%s,
            is_certified=%s,cert_grade=%s,area_scores_json=%s,finalized_by=%s,finalized_at=UTC_TIMESTAMP(),calculated_at=UTC_TIMESTAMP()
            WHERE student_id=%s AND snapshot_type='GRADUATION_FINAL'""",
            values,
        )
    else:
        await cur.execute(
            """INSERT INTO student_certification_snapshots
            (policy_year_id,total_score,is_certified,cert_grade,area_scores_json,finalized_by,student_id,snapshot_type,finalized_at)
            VALUES (%s,%s,%s,%s,%s,%s,%s,'GRADUATION_FINAL',UTC_TIMESTAMP())""",
            values,
        )
