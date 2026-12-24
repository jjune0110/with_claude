"""출결. 조회는 전원(수업정보), 입력·수정은 원장과 해당 수업의 담당 강사만 가능하다."""
from __future__ import annotations

from datetime import date, timedelta

from . import audit
from .common import PermissionDenied, ValidationError, normalize_date, now_str
from .permissions import PermissionService
from .roster import class_roster

STATUSES = ("출석", "결석", "지각", "보강완료")


class AttendanceService:
    def __init__(self, conn, user):
        self.conn = conn
        self.user = user
        self.perm = PermissionService(conn)

    def _class_exists(self, class_id: int) -> None:
        if not self.conn.execute("SELECT 1 FROM class WHERE id = ?", (class_id,)).fetchone():
            raise ValidationError("수업을 찾을 수 없습니다.")

    def sheet(self, class_id: int, day: str) -> dict:
        """해당 일자의 출결부: 명단 + 기존 기록."""
        self._class_exists(class_id)
        day = normalize_date(day)
        records = {r["enrollment_id"]: r for r in self.conn.execute(
            """SELECT a.enrollment_id, a.status, a.makeup_date FROM attendance a
                 JOIN enrollment e ON e.id = a.enrollment_id
                WHERE e.class_id = ? AND a.date = ?""", (class_id, day))}
        rows = class_roster(self.conn, class_id, day, records.keys())
        for row in rows:
            rec = records.get(row["enrollment_id"])
            row["status"] = rec["status"] if rec else ""
            row["makeup_date"] = rec["makeup_date"] if rec else ""
        return {"date": day, "rows": rows, "editable": self.perm.can_teach_class(self.user, class_id)}

    def save_sheet(self, class_id: int, day: str, entries) -> dict:
        """entries: [{enrollment_id, status, makeup_date}]. status 가 비어 있으면 해당 일자 기록을 지운다."""
        self._class_exists(class_id)
        if not self.perm.can_teach_class(self.user, class_id):
            raise PermissionDenied("담당 수업만 출결을 입력할 수 있습니다.")
        day = normalize_date(day)
        if not isinstance(entries, list):
            raise ValidationError("잘못된 요청입니다.")
        valid = {r[0] for r in self.conn.execute("SELECT id FROM enrollment WHERE class_id = ?", (class_id,))}
        parsed = []
        for entry in entries:
            try:
                eid = int(entry.get("enrollment_id"))
            except (TypeError, ValueError, AttributeError):
                raise ValidationError("잘못된 요청입니다.") from None
            if eid not in valid:
                raise ValidationError("이 수업의 수강생이 아닙니다.")
            status = (entry.get("status") or "").strip()
            if status and status not in STATUSES:
                raise ValidationError("출결 상태가 올바르지 않습니다.")
            makeup = None
            if status == "보강완료":
                if not str(entry.get("makeup_date") or "").strip():
                    raise ValidationError("'보강 완료'는 보강 일자를 입력해야 합니다.")
                makeup = normalize_date(entry.get("makeup_date"))
            parsed.append((eid, status, makeup))
        saved = cleared = 0
        with self.conn:
            for eid, status, makeup in parsed:
                if status:
                    self.conn.execute(
                        """INSERT INTO attendance(enrollment_id, date, status, makeup_date, recorded_by, recorded_at)
                           VALUES (?, ?, ?, ?, ?, ?)
                           ON CONFLICT(enrollment_id, date) DO UPDATE SET
                               status = excluded.status, makeup_date = excluded.makeup_date,
                               recorded_by = excluded.recorded_by, recorded_at = excluded.recorded_at""",
                        (eid, day, status, makeup, self.user.id, now_str()))
                    saved += 1
                else:
                    cleared += self.conn.execute(
                        "DELETE FROM attendance WHERE enrollment_id = ? AND date = ?", (eid, day)).rowcount
            audit.log(self.conn, self.user.id, "attendance.save", f"class:{class_id}", f"{day} 저장 {saved} / 삭제 {cleared}")
        return {"saved": saved, "cleared": cleared}

    def student_history(self, student_id: int, limit: int = 20, days: int = 30, today: date | None = None) -> dict:
        today = today or date.today()
        since = (today - timedelta(days=days)).isoformat()
        recent = [dict(r) for r in self.conn.execute(
            """SELECT a.date, c.name AS class_name, a.status, a.makeup_date
                 FROM attendance a JOIN enrollment e ON e.id = a.enrollment_id JOIN class c ON c.id = e.class_id
                WHERE e.student_id = ? ORDER BY a.date DESC, c.name LIMIT ?""", (student_id, limit))]
        counts = {s: 0 for s in STATUSES}
        for r in self.conn.execute(
                """SELECT a.status, COUNT(*) AS n FROM attendance a JOIN enrollment e ON e.id = a.enrollment_id
                    WHERE e.student_id = ? AND a.date >= ? GROUP BY a.status""", (student_id, since)):
            counts[r["status"]] = r["n"]
        return {"recent": recent, "counts": counts, "days": days}
