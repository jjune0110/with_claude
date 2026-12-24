"""수업 명단: 특정 일자에 해당 수업을 수강 중이던 학생 목록 (출결·성적 입력 대상)."""
from __future__ import annotations

from .common import parse_date


def active_on(status: str, status_changed_at: str, start_date: str, day: str) -> bool:
    """수강 시작일 이후이고, 휴원·종료라면 상태 변경일 이전인 날짜만 대상이다.

    상태 변경 이력은 보관하지 않으므로 '현재 상태 + 변경일'로 과거 일자를 추정한다.
    (예: 5/10 휴원 → 5/9 이전 일자는 대상, 5/10 이후는 제외)
    """
    d = parse_date(day)
    if d < parse_date(start_date):
        return False
    if status == "수강중":
        return True
    return d < parse_date(status_changed_at)


def class_roster(conn, class_id: int, day: str, include_enrollment_ids=()):
    """[{enrollment_id, student_id, student_name, grade}] 이름순. include_enrollment_ids 는 이미 기록이 있는 수강."""
    rows = conn.execute(
        """SELECT e.id AS enrollment_id, e.status, e.status_changed_at, e.start_date,
                  s.id AS student_id, s.name AS student_name, s.grade, l.label AS student_label
             FROM enrollment e JOIN student s ON s.id = e.student_id
             JOIN student_label l ON l.student_id = s.id
            WHERE e.class_id = ? ORDER BY s.name, s.id""", (class_id,)).fetchall()
    keep = set(include_enrollment_ids)
    out = []
    for r in rows:
        if r["enrollment_id"] in keep or active_on(r["status"], r["status_changed_at"], r["start_date"], day):
            out.append({"enrollment_id": r["enrollment_id"], "student_id": r["student_id"],
                        "student_name": r["student_name"], "student_label": r["student_label"], "grade": r["grade"]})
    return out
