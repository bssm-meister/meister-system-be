from core.exceptions import AppException, ErrorCode

OFFICIAL = (
    ("직업기초능력", 10, 90),
    ("전문기술역량", 30, 270),
    ("인성/직업의식", 20, 180),
    ("인문학적 소양", 20, 180),
    ("외국어 능력", 20, 180),
)


async def seed(cur, year_id):
    await cur.execute("SELECT area_id FROM certification_areas WHERE year_id=%s LIMIT 1", (year_id,))
    if await cur.fetchone():
        raise AppException(ErrorCode.CONFLICT)
    await cur.execute("SELECT policy_id FROM certification_policies WHERE year_id=%s LIMIT 1", (year_id,))
    if await cur.fetchone():
        raise AppException(ErrorCode.CONFLICT, "해당 학년도에 인증 정책이 이미 존재합니다.")
    await cur.execute(
        """INSERT INTO certification_policies(year_id, required_min_area_grade, pass_grades_json)
        VALUES (%s,'B',JSON_ARRAY('S','A','B'))""",
        (year_id,),
    )
    for order, (name, ratio, score) in enumerate(OFFICIAL, 1):
        await cur.execute(
            """INSERT INTO certification_areas(year_id,name,ratio_pct,max_score,display_order)
            VALUES (%s,%s,%s,%s,%s)""",
            (year_id, name, ratio, score, order),
        )
        area_id = cur.lastrowid
        await cur.executemany(
            "INSERT INTO area_grade_thresholds(year_id,area_id,grade) VALUES (%s,%s,%s)",
            [(year_id, area_id, g) for g in range(4)],
        )
    await cur.execute(
        """SELECT name,ratio_pct,max_score FROM certification_areas
        WHERE year_id=%s ORDER BY display_order""",
        (year_id,),
    )
    rows = await cur.fetchall()
    if (
        tuple((r["name"], r["ratio_pct"], r["max_score"]) for r in rows) != OFFICIAL
        or sum(r["ratio_pct"] for r in rows) != 100
        or sum(r["max_score"] for r in rows) != 900
    ):
        raise AppException(ErrorCode.VALIDATION_ERROR, "공식 5영역 배점 오류")
