from services.calculator import calculate_student_certification as calc


def test_minimum_and_pass_list_both_apply():
    areas = [{"area_id": i, "name": str(i), "max_score": 100} for i in range(1, 6)]
    rows = [{"area_id": i, "item_id": i, "status_code": 3, "granted_score": 70} for i in range(1, 6)]
    policy = {"required_min_area_grade": "A", "pass_grades_json": ["S", "A", "B"]}
    assert not calc(areas, rows, [], policy=policy)["canPrintEvaluation"]
    for row in rows:
        row["granted_score"] = 80
    assert calc(areas, rows, [], policy=policy)["canPrintEvaluation"]
