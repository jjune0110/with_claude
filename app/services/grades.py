"""성적·진도. 조회는 전원(수업정보), 입력·수정·삭제는 원장과 해당 수업의 담당 강사만 가능하다."""
from __future__ import annotations

from . import audit
from .common import PermissionDenied, ValidationError, normalize_date, now_str
from .permissions import PermissionService
from .roster import class_roster


def _number(value, label: str) -> float:
    try:
        number = float(str(value).replace(",", "").strip())
    except ValueError:
        raise ValidationError(f"{label}: 숫자를 입력하십시오.") from None
    if number != number or number in (float("inf"), float("-inf")):
        raise ValidationError(f"{label}: 숫자를 입력하십시오.")
    return number


def _check_score(score: float, max_score: float) -> None:
    if max_score <= 0:
        raise ValidationError("만점은 0보다 커야 합니다.")
    if score < 0 or score > max_score:
        raise ValidationError(f"점수는 0 이상 만점({max_score:g}) 이하로 입력하십시오.")


def _text(value, label: str, max_len: int, required: bool = False) -> str:
    text = (value or "").strip()
    if required and not text:
        raise ValidationError(f"{label}: 필수 입력 항목입니다.")
    if len(text) > max_len:
        raise ValidationError(f"{label}: {max_len}자 이내로 입력하십시오.")
    return text


class GradeService:
    def __init__(self, conn, user):
        self.conn = conn
        self.user = user
        self.perm = PermissionService(conn)

    def _class_exists(self, class_id: int) -> None:
        if not self.conn.execute("SELECT 1 FROM class WHERE id = ?", (class_id,)).fetchone():
            raise ValidationError("수업을 찾을 수 없습니다.")

    def _require_teach(self, class_id: int) -> None:
        if not self.perm.can_teach_class(self.user, class_id):
            raise PermissionDenied("담당 수업만 성적·진도를 입력할 수 있습니다.")

    def roster(self, class_id: int, day: str):
        self._class_exists(class_id)
        return class_roster(self.conn, class_id, normalize_date(day))

    def list_records(self, class_id: int, limit: int = 200) -> dict:
        self._class_exists(class_id)
        rows = [dict(r) for r in self.conn.execute(
            """SELECT g.id, g.kind, g.date, g.title, g.score, g.max_score, g.note, s.name AS student_name,
                      l.label AS student_label, s.id AS student_id, u.name AS recorded_by
                 FROM grade_record g JOIN enrollment e ON e.id = g.enrollment_id JOIN student s ON s.id = e.student_id
                 JOIN student_label l ON l.student_id = s.id
                 LEFT JOIN user u ON u.id = g.recorded_by
                WHERE e.class_id = ? ORDER BY g.date DESC, g.id DESC LIMIT ?""", (class_id, limit))]
        return {"records": rows, "editable": self.perm.can_teach_class(self.user, class_id)}

    def student_records(self, student_id: int, limit: int = 20):
        return [dict(r) for r in self.conn.execute(
            """SELECT g.date, g.kind, g.title, g.score, g.max_score, g.note, c.name AS class_name
                 FROM grade_record g JOIN enrollment e ON e.id = g.enrollment_id JOIN class c ON c.id = e.class_id
                WHERE e.student_id = ? ORDER BY g.date DESC, g.id DESC LIMIT ?""", (student_id, limit))]

    def _enrollments_of(self, class_id: int):
        return {r[0] for r in self.conn.execute("SELECT id FROM enrollment WHERE class_id = ?", (class_id,))}

    def add_scores(self, class_id: int, day: str, title: str, max_score, scores: dict) -> int:
        """scores: {enrollment_id: 점수 문자열}. 빈 값은 건너뛴다."""
        self._class_exists(class_id)
        self._require_teach(class_id)
        day = normalize_date(day)
        title = _text(title, "평가명", 100, required=True)
        max_value = _number(max_score, "만점")
        if not isinstance(scores, dict):
            raise ValidationError("잘못된 요청입니다.")
        valid = self._enrollments_of(class_id)
        entries = []
        for key, raw in scores.items():
            if raw is None or not str(raw).strip():
                continue
            try:
                eid = int(key)
            except ValueError:
                raise ValidationError("잘못된 요청입니다.") from None
            if eid not in valid:
                raise ValidationError("이 수업의 수강생이 아닙니다.")
            value = _number(raw, "점수")
            _check_score(value, max_value)
            entries.append((eid, value))
        if not entries:
            raise ValidationError("입력된 점수가 없습니다.")
        with self.conn:
            for eid, value in entries:
                self.conn.execute(
                    """INSERT INTO grade_record(enrollment_id, kind, date, title, score, max_score, note, recorded_by, recorded_at)
                       VALUES (?, '성적', ?, ?, ?, ?, '', ?, ?)""",
                    (eid, day, title, value, max_value, self.user.id, now_str()))
            audit.log(self.conn, self.user.id, "grade.add", f"class:{class_id}", f"{day} {len(entries)}건")
        return len(entries)

    def add_progress(self, class_id: int, day: str, note: str, enrollment_id=None) -> int:
        """enrollment_id 가 없으면 해당 일자 수업 명단 전체에 같은 진도를 기록한다."""
        self._class_exists(class_id)
        self._require_teach(class_id)
        day = normalize_date(day)
        note = _text(note, "진도 내용", 500, required=True)
        if enrollment_id in (None, ""):
            targets = [r["enrollment_id"] for r in class_roster(self.conn, class_id, day)]
            if not targets:
                raise ValidationError("해당 일자에 수강 중인 학생이 없습니다.")
        else:
            targets = [int(enrollment_id)]
            if targets[0] not in self._enrollments_of(class_id):
                raise ValidationError("이 수업의 수강생이 아닙니다.")
        with self.conn:
            for eid in targets:
                self.conn.execute(
                    """INSERT INTO grade_record(enrollment_id, kind, date, title, note, recorded_by, recorded_at)
                       VALUES (?, '진도', ?, '', ?, ?, ?)""", (eid, day, note, self.user.id, now_str()))
            audit.log(self.conn, self.user.id, "progress.add", f"class:{class_id}", f"{day} {len(targets)}건")
        return len(targets)

    def _record(self, record_id: int):
        row = self.conn.execute(
            """SELECT g.id, g.kind, e.class_id FROM grade_record g JOIN enrollment e ON e.id = g.enrollment_id
                WHERE g.id = ?""", (record_id,)).fetchone()
        if row is None:
            raise ValidationError("기록을 찾을 수 없습니다.")
        self._require_teach(row["class_id"])
        return row

    def update_record(self, record_id: int, day, title, score, max_score, note) -> None:
        row = self._record(record_id)
        day = normalize_date(day)
        with self.conn:
            if row["kind"] == "성적":
                title = _text(title, "평가명", 100, required=True)
                max_value = _number(max_score, "만점")
                value = _number(score, "점수")
                _check_score(value, max_value)
                self.conn.execute(
                    "UPDATE grade_record SET date=?, title=?, score=?, max_score=?, recorded_by=?, recorded_at=? WHERE id=?",
                    (day, title, value, max_value, self.user.id, now_str(), record_id))
            else:
                note = _text(note, "진도 내용", 500, required=True)
                self.conn.execute(
                    "UPDATE grade_record SET date=?, note=?, recorded_by=?, recorded_at=? WHERE id=?",
                    (day, note, self.user.id, now_str(), record_id))
            audit.log(self.conn, self.user.id, "grade.update", f"record:{record_id}")

    def delete_record(self, record_id: int) -> None:
        self._record(record_id)
        with self.conn:
            self.conn.execute("DELETE FROM grade_record WHERE id = ?", (record_id,))
            audit.log(self.conn, self.user.id, "grade.delete", f"record:{record_id}")
