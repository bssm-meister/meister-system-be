"""만료 학생 및 2개 학년도 경과 졸업생 PII 영구 파기 공통 트랜잭션 헬퍼."""

from typing import Any


async def purge_expired_student_in_tx(
    cur: Any,
    sid: int,
    suuid: str | None,
    files_to_unlink: list[str],
) -> None:
    """트랜잭션 내부에서 보존 기한 만료 학생의 모든 하위 데이터 및 PII를 완전 파기합니다."""
    for stu_fp_sql in (
        "SELECT file_path FROM submissions WHERE student_id = %s AND file_path IS NOT NULL AND file_path != ''",
        "SELECT file_path FROM volunteer_plans WHERE student_id = %s AND file_path IS NOT NULL AND file_path != ''",
        "SELECT file_path FROM volunteer_records WHERE student_id = %s AND file_path IS NOT NULL AND file_path != ''",
    ):
        await cur.execute(stu_fp_sql, (sid,))
        for fp_row in await cur.fetchall() or []:
            if fp_row.get("file_path"):
                files_to_unlink.append(str(fp_row["file_path"]))

    await cur.execute(
        "DELETE sl FROM submissions_logs sl JOIN submissions s ON sl.submission_id = s.submission_id WHERE s.student_id = %s",
        (sid,),
    )
    await cur.execute("DELETE FROM submissions WHERE student_id = %s", (sid,))
    await cur.execute("DELETE FROM volunteer_records WHERE student_id = %s", (sid,))
    await cur.execute("DELETE FROM volunteer_plans WHERE student_id = %s", (sid,))
    await cur.execute(
        "DELETE ml FROM merits_log ml JOIN merits m ON ml.merits_point_id = m.merits_point_id WHERE m.student_id = %s",
        (sid,),
    )
    await cur.execute("DELETE FROM merits WHERE student_id = %s", (sid,))
    await cur.execute("DELETE FROM student_academic_records WHERE student_id = %s", (sid,))
    await cur.execute("DELETE FROM student_certification_snapshots WHERE student_id = %s", (sid,))
    await cur.execute("DELETE FROM certification_awards WHERE student_id = %s", (sid,))
    await cur.execute(
        """
        UPDATE promotion_batch_items
        SET student_name = CONCAT('파기완료_', COALESCE(student_id, batch_item_id)),
            student_uid = CONCAT('PURGED-', COALESCE(student_id, batch_item_id))
        WHERE student_id = %s
        """,
        (sid,),
    )
    # M-06: 교사에게 발송된 만료 학생 관련 벌점 임계치 알림도 함께 파기
    await cur.execute(
        "DELETE FROM notifications WHERE target_type = 'MERIT_THRESHOLD' AND target_id LIKE %s",
        (f"{sid}:%",),
    )

    if suuid:
        await cur.execute(
            "DELETE cm FROM chat_messages cm JOIN chat_conversations cc ON cm.conversation_id = cc.conversation_id WHERE cc.user_uuid = %s",
            (suuid,),
        )
        await cur.execute("DELETE FROM chat_conversations WHERE user_uuid = %s", (suuid,))
        await cur.execute("DELETE FROM notifications WHERE recipient_uuid = %s", (suuid,))
        await cur.execute("DELETE FROM password_reset_tokens WHERE user_uuid = %s", (suuid,))
        await cur.execute(
            """
            UPDATE users
            SET id = CONCAT('purged_', uuid),
                password = '!PURGED!',
                email = NULL,
                is_deleted = TRUE
            WHERE uuid = %s
            """,
            (suuid,),
        )

    await cur.execute(
        """
        UPDATE students
        SET student_uid = CONCAT('PURGED-', student_id),
            name = CONCAT('파기완료_', student_id),
            email = CONCAT('purged_', student_id, '@deleted.invalid'),
            is_deleted = TRUE,
            retention_until = NULL
        WHERE student_id = %s
        """,
        (sid,),
    )
