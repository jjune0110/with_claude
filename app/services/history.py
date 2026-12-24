"""수정 이력 조회 (원장 전용). 개인정보·메모의 값은 기록되지 않으므로 화면에도 나타나지 않는다."""
from __future__ import annotations

from .common import PermissionDenied, ValidationError

LABELS = {
    "family.create": "가족 등록", "family.update": "가족 이름 변경", "family.delete": "가족 삭제", "family.memo": "가족 메모 수정",
    "guardian.create": "보호자 등록", "guardian.update": "보호자 수정", "guardian.delete": "보호자 삭제",
    "student.create": "학생 등록", "student.update": "학생 수정", "student.delete": "학생 삭제",
    "student.private.update": "개인정보 수정",
    "class.create": "수업 등록", "class.update": "수업 수정", "class.delete": "수업 삭제", "class.teachers": "담당 강사 지정",
    "enrollment.create": "수강 등록", "enrollment.status": "수강 상태 변경", "enrollment.delete": "수강 등록 취소",
    "user.create": "사용자 추가", "user.reset_pin": "PIN 재설정", "user.activate": "사용자 사용 재개",
    "user.deactivate": "사용자 사용 중지", "setting.update": "설정 변경",
    "attendance.save": "출결 저장", "grade.add": "성적 입력", "progress.add": "진도 입력",
    "grade.update": "성적·진도 수정", "grade.delete": "성적·진도 삭제",
    "invoice.generate": "월 청구 생성", "invoice.create": "특강 청구 생성", "invoice.paid": "납부 처리",
    "invoice.unpaid": "납부 취소", "invoice.adjust": "금액 조정", "invoice.delete": "청구 삭제",
    "notification.create": "알림 생성", "notification.status": "알림 상태 변경", "notification.body": "알림 문구 수정",
    "notification.delete": "알림 삭제", "template.update": "문구 틀 수정", "backup.run": "백업",
}
CATEGORIES = {
    "학생": ("student",), "가족": ("family", "guardian"), "수업·수강": ("class", "enrollment"), "출결": ("attendance",),
    "성적·진도": ("grade", "progress"), "수납": ("invoice",), "알림": ("notification", "template"),
    "사용자·설정": ("user", "setting"), "백업": ("backup",),
}
_TARGET_QUERIES = {
    "student": ("학생", "SELECT label FROM student_label WHERE student_id = ?"), "family": ("가족", "SELECT name FROM family WHERE id = ?"),
    "class": ("수업", "SELECT name FROM class WHERE id = ?"), "user": ("사용자", "SELECT name FROM user WHERE id = ?"),
    "guardian": ("보호자", "SELECT name FROM guardian WHERE id = ?"),
}


class HistoryService:
    def __init__(self, conn, user):
        self.conn = conn
        self.user = user

    def _target(self, raw: str) -> str:
        kind, _, ident = (raw or "").partition(":")
        if kind in _TARGET_QUERIES and ident.isdigit():
            label, sql = _TARGET_QUERIES[kind]
            row = self.conn.execute(sql, (int(ident),)).fetchone()
            return f"{label} {row[0]}" if row else f"{label} #{ident} (삭제됨)"
        if ident.isdigit():
            return f"{ {'invoice': '청구', 'enrollment': '수강', 'record': '기록', 'notification': '알림'}.get(kind, kind) } #{ident}"
        return raw or ""

    def list(self, category=None, user_id=None, limit: int = 200, before_id=None) -> dict:
        if not self.user.is_director:
            raise PermissionDenied("수정 이력은 원장만 볼 수 있습니다.")
        where, params = ["1=1"], []
        if category:
            if category not in CATEGORIES:
                raise ValidationError("분류가 올바르지 않습니다.")
            prefixes = CATEGORIES[category]
            where.append("(" + " OR ".join("a.action LIKE ?" for _ in prefixes) + ")")
            params += [f"{p}.%" for p in prefixes]
        if user_id:
            where.append("a.user_id = ?")
            params.append(int(user_id))
        if before_id:
            where.append("a.id < ?")
            params.append(int(before_id))
        limit = max(1, min(int(limit), 500))
        rows = self.conn.execute(
            f"""SELECT a.id, a.at, a.action, a.target, a.detail, u.name AS user_name
                  FROM audit_log a LEFT JOIN user u ON u.id = a.user_id
                 WHERE {' AND '.join(where)} ORDER BY a.id DESC LIMIT ?""", params + [limit + 1]).fetchall()
        has_more = len(rows) > limit
        out = [{"id": r["id"], "at": r["at"], "user": r["user_name"] or "(시스템)",
                "action": LABELS.get(r["action"], r["action"]), "target": self._target(r["target"]), "detail": r["detail"]}
               for r in rows[:limit]]
        return {"rows": out, "has_more": has_more, "categories": list(CATEGORIES)}
