"""알림: 문구 자동 생성 → 이력 저장 → 직접 발송 후 상태 처리. 채널은 app/notify 에서 교체할 수 있다.

- 결석 안내: 같은 날 같은 가족의 결석을 한 건으로 묶는다 (형제 결석 통합). 원장 전체 / 강사 담당 수업만
- 미납 안내: 가족 단위 합산. 원장 전용
- 성적 안내: 학생별 성적 기록 1건당 1통. 원장 전체 / 강사 담당 수업만
- 수신 대상: 가족의 보호자 중 '연락 제한'이 아니고 연락처가 있는 사람
- 같은 대상(ref_key)은 중복 생성하지 않는다
"""
from __future__ import annotations

import json
import re
from datetime import date, timedelta

from ..db.schema import DEFAULT_TEMPLATES
from ..notify import get_channel
from ..notify.base import ChannelError
from . import audit, settings
from .billing import BillingService
from .common import PermissionDenied, ValidationError, normalize_date, now_str
from .permissions import PermissionService

TYPES = ("결석", "미납", "성적")
STATUSES = ("대기", "발송완료", "실패")
PLACEHOLDERS = {
    "결석": ("학원명", "보호자", "날짜", "내역"),
    "미납": ("학원명", "보호자", "내역", "합계"),
    "성적": ("학원명", "보호자", "학생", "수업", "평가명", "점수", "날짜"),
}
BODY_LIMIT = 1000
_PLACEHOLDER_RE = re.compile(r"\{([^{}]*)\}")


def render(template: str, values: dict) -> str:
    return _PLACEHOLDER_RE.sub(lambda m: str(values.get(m.group(1), m.group(0))), template)


def validate_template(kind: str, body: str) -> str:
    body = (body or "").strip()
    if not body:
        raise ValidationError("문구를 입력하십시오.")
    if len(body) > BODY_LIMIT:
        raise ValidationError(f"문구는 {BODY_LIMIT}자 이내로 입력하십시오.")
    unknown = sorted(set(_PLACEHOLDER_RE.findall(body)) - set(PLACEHOLDERS[kind]))
    if unknown:
        raise ValidationError("사용할 수 없는 항목입니다: " + ", ".join("{%s}" % u for u in unknown)
                              + " / 사용 가능: " + ", ".join("{%s}" % p for p in PLACEHOLDERS[kind]))
    return body


def _money(n: int) -> str:
    return f"{n:,}원"


class NotificationService:
    def __init__(self, conn, user):
        self.conn = conn
        self.user = user
        self.perm = PermissionService(conn)
        self.billing = BillingService(conn, user)

    def _log(self, action: str, target: str = "", detail: str = "") -> None:
        audit.log(self.conn, self.user.id, action, target, detail)

    def _require_director(self) -> None:
        if not self.user.is_director:
            raise PermissionDenied("원장만 수행할 수 있습니다.")

    # ---------- 문구 틀 ----------
    def _template(self, kind: str) -> str:
        row = self.conn.execute("SELECT body FROM notification_template WHERE type = ?", (kind,)).fetchone()
        return row[0] if row else DEFAULT_TEMPLATES[kind]

    def templates(self) -> dict:
        self._require_director()
        return {k: {"body": self._template(k), "placeholders": list(PLACEHOLDERS[k]),
                    "is_default": self._template(k) == DEFAULT_TEMPLATES[k]} for k in TYPES}

    def save_template(self, kind: str, body: str) -> None:
        """본문이 비어 있으면 기본 문구로 되돌린다."""
        self._require_director()
        if kind not in TYPES:
            raise ValidationError("알림 종류가 올바르지 않습니다.")
        body = DEFAULT_TEMPLATES[kind] if not (body or "").strip() else validate_template(kind, body)
        with self.conn:
            self.conn.execute(
                "INSERT INTO notification_template(type, body, updated_by, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(type) DO UPDATE SET body = excluded.body, updated_by = excluded.updated_by, "
                "updated_at = excluded.updated_at", (kind, body, self.user.id, now_str()))
            self._log("template.update", kind)

    # ---------- 대상·문구 만들기 ----------
    def _recipients(self, family_id):
        """(수신 보호자 목록, 안내 문구 목록)"""
        if not family_id:
            return [], ["가족이 지정되지 않아 보호자 정보가 없습니다."]
        guardians = [dict(r) for r in self.conn.execute(
            "SELECT name, relation, phone, contact_restricted FROM guardian WHERE family_id = ? ORDER BY id", (family_id,))]
        usable = [{"name": g["name"], "relation": g["relation"], "phone": g["phone"]}
                  for g in guardians if not g["contact_restricted"] and g["phone"].strip()]
        warnings = []
        restricted = sum(1 for g in guardians if g["contact_restricted"])
        if not guardians:
            warnings.append("등록된 보호자가 없습니다.")
        elif not usable:
            warnings.append("연락 가능한 보호자가 없습니다. (연락 제한이거나 연락처 없음)")
        if restricted and usable:
            warnings.append(f"연락 제한 보호자 {restricted}명은 제외했습니다.")
        return usable, warnings

    @staticmethod
    def _salutation(recipients) -> str:
        return f"{recipients[0]['name']}님" if len(recipients) == 1 else "학부모님"

    def _values(self, recipients, **extra) -> dict:
        return {"학원명": settings.get_text(self.conn, "academy_name"), "보호자": self._salutation(recipients), **extra}

    def _allowed_classes(self, class_id):
        """None = 전체 수업. 강사는 담당 수업만 허용한다."""
        if self.user.is_director:
            return [class_id] if class_id else None
        mine = [r[0] for r in self.conn.execute("SELECT class_id FROM class_teacher WHERE user_id = ?", (self.user.id,))]
        if class_id:
            if class_id not in mine:
                raise PermissionDenied("담당 수업만 알림을 만들 수 있습니다.")
            return [class_id]
        return mine

    def _existing(self, keys):
        if not keys:
            return set()
        marks = ",".join("?" * len(keys))
        return {r[0] for r in self.conn.execute(f"SELECT ref_key FROM notification WHERE ref_key IN ({marks})", list(keys))}

    def _finish(self, items):
        existing = self._existing([i["key"] for i in items])
        for item in items:
            item["exists"] = item["key"] in existing
            item["creatable"] = bool(item["recipients"])
        return items

    def preview(self, kind: str, day=None, class_id=None, date_from=None):
        if kind not in TYPES:
            raise ValidationError("알림 종류가 올바르지 않습니다.")
        if kind == "결석":
            return self._preview_absence(normalize_date(day), class_id)
        if kind == "미납":
            return self._preview_unpaid()
        return self._preview_score(class_id, date_from)

    def _preview_absence(self, day: str, class_id):
        allowed = self._allowed_classes(class_id)
        sql = """SELECT s.id AS sid, s.name AS sname, l.label AS slabel, s.family_id, f.name AS fname, c.name AS cname
                   FROM attendance a JOIN enrollment e ON e.id = a.enrollment_id
                   JOIN student s ON s.id = e.student_id JOIN student_label l ON l.student_id = s.id
                   JOIN class c ON c.id = e.class_id
                   LEFT JOIN family f ON f.id = s.family_id
                  WHERE a.date = ? AND a.status = '결석'"""
        params = [day]
        if allowed is not None:
            if not allowed:
                return []
            sql += f" AND c.id IN ({','.join('?' * len(allowed))})"
            params += allowed
        sql += " ORDER BY s.name, s.id, c.name"
        groups: dict = {}
        for r in self.conn.execute(sql, params):
            if not self.perm.can_view_private(self.user, r["sid"]):
                continue
            key = f"f{r['family_id']}" if r["family_id"] else f"s{r['sid']}"
            g = groups.setdefault(key, {"title": r["fname"] or r["slabel"], "family_id": r["family_id"], "students": {}})
            g["students"].setdefault(r["sid"], {"name": r["sname"], "label": r["slabel"], "classes": []})["classes"].append(r["cname"])
        items = []
        template = self._template("결석")
        for key, g in groups.items():
            detail = ", ".join(f"{v['name']}({'·'.join(v['classes'])})" for v in g["students"].values())        # 학부모 문구용: 실제 이름
            staff = ", ".join(f"{v['label']}({'·'.join(v['classes'])})" for v in g["students"].values())         # 직원 화면용: 구분 표시
            recipients, warnings = self._recipients(g["family_id"])
            message = render(template, self._values(recipients, 날짜=day, 내역=detail))
            items.append({"key": f"결석:{day}:{key}", "title": g["title"], "detail": f"{day} 결석 - {staff}",
                          "recipients": recipients, "warnings": warnings, "message": message,
                          "family_id": g["family_id"]})
        return self._finish(items)

    def _preview_unpaid(self):
        self._require_director()
        summary = self.billing.unpaid_summary()
        template = self._template("미납")
        today = date.today().isoformat()
        items = []
        for g in summary["groups"]:
            family_id = int(g["key"][1:]) if g["is_family"] else None
            if not g["is_family"]:
                row = self.conn.execute("SELECT family_id FROM student WHERE id = ?", (int(g["key"][1:]),)).fetchone()
                family_id = row["family_id"] if row else None
            recipients, warnings = self._recipients(family_id)
            lines = "\n".join(f"- {i['student_name']} {i['class_name']} {i['billing_month']}: {_money(i['final_amount'])}"
                              for i in g["items"])
            message = render(template, self._values(recipients, 내역=lines, 합계=_money(g["total"])))
            items.append({"key": f"미납:{today}:{g['key']}", "title": g["label"],
                          "detail": f"미납 {g['count']}건 / {_money(g['total'])} (가장 오래된 청구 {g['oldest_month']})",
                          "recipients": recipients, "warnings": warnings, "message": message, "family_id": family_id})
        return self._finish(items)

    def _preview_score(self, class_id, date_from):
        if not class_id:
            raise ValidationError("수업을 선택하십시오.")
        self._allowed_classes(class_id)
        since = normalize_date(date_from) if date_from else (date.today() - timedelta(days=14)).isoformat()
        rows = self.conn.execute(
            """SELECT g.id, g.date, g.title, g.score, g.max_score, s.id AS sid, s.name AS sname, l.label AS slabel, s.family_id, c.name AS cname
                 FROM grade_record g JOIN enrollment e ON e.id = g.enrollment_id JOIN student s ON s.id = e.student_id
                 JOIN student_label l ON l.student_id = s.id
                 JOIN class c ON c.id = e.class_id
                WHERE c.id = ? AND g.kind = '성적' AND g.date >= ? ORDER BY g.date DESC, s.name, g.id""",
            (class_id, since)).fetchall()
        template = self._template("성적")
        items = []
        for r in rows:
            if not self.perm.can_view_private(self.user, r["sid"]):
                continue
            recipients, warnings = self._recipients(r["family_id"])
            score = f"{r['score']:g} / {r['max_score']:g}점 ({round(r['score'] / r['max_score'] * 100)}%)"
            message = render(template, self._values(recipients, 학생=r["sname"], 수업=r["cname"], 평가명=r["title"],
                                                    점수=score, 날짜=r["date"]))
            items.append({"key": f"성적:{r['id']}", "title": r["slabel"], "detail": f"{r['cname']} {r['title']} ({r['date']}) {score}",
                          "recipients": recipients, "warnings": warnings, "message": message, "family_id": r["family_id"]})
        return self._finish(items)

    def generate(self, kind: str, keys, day=None, class_id=None, date_from=None) -> dict:
        if not isinstance(keys, list) or not keys:
            raise ValidationError("알림을 만들 대상을 선택하십시오.")
        items = {i["key"]: i for i in self.preview(kind, day, class_id, date_from)}
        created = skipped = 0
        with self.conn:
            for key in keys:
                item = items.get(key)
                if item is None:
                    raise ValidationError("대상이 아닌 항목이 포함되어 있습니다. 목록을 다시 불러오십시오.")
                if item["exists"] or not item["creatable"]:
                    skipped += 1
                    continue
                self.conn.execute(
                    """INSERT INTO notification(family_id, type, subject, recipients_json, body, channel, status,
                                                ref_key, created_by, created_at)
                       VALUES (?, ?, ?, ?, ?, '수동', '대기', ?, ?, ?)""",
                    (item["family_id"], kind, f"{item['title']} - {item['detail']}"[:200],
                     json.dumps(item["recipients"], ensure_ascii=False), item["message"], key, self.user.id, now_str()))
                created += 1
            self._log("notification.create", kind, f"{created}건 생성 / {skipped}건 제외")
        return {"created": created, "skipped": skipped}

    # ---------- 이력 ----------
    def _visible(self):
        return ("", []) if self.user.is_director else (" AND n.created_by = ?", [self.user.id])

    def list(self, status=None, kind=None, keyword=None, limit: int = 100) -> dict:
        extra, params = self._visible()
        where = "1=1" + extra
        if status:
            if status not in STATUSES:
                raise ValidationError("상태가 올바르지 않습니다.")
            where += " AND n.status = ?"
            params.append(status)
        if kind:
            if kind not in TYPES:
                raise ValidationError("알림 종류가 올바르지 않습니다.")
            where += " AND n.type = ?"
            params.append(kind)
        if keyword and keyword.strip():
            where += " AND n.subject LIKE ?"
            params.append(f"%{keyword.strip()}%")
        rows = self.conn.execute(
            f"""SELECT n.id, n.type, n.subject, n.recipients_json, n.body, n.channel, n.status, n.error, n.created_at,
                       n.sent_at, u.name AS created_by FROM notification n LEFT JOIN user u ON u.id = n.created_by
                 WHERE {where} ORDER BY n.id DESC LIMIT ?""", params + [max(1, min(int(limit), 500))]).fetchall()
        out = []
        for r in rows:
            item = dict(r)
            item["recipients"] = json.loads(item.pop("recipients_json"))
            out.append(item)
        extra2, params2 = self._visible()
        counts = {s: 0 for s in STATUSES}
        for r in self.conn.execute(f"SELECT n.status, COUNT(*) AS c FROM notification n WHERE 1=1{extra2} GROUP BY n.status", params2):
            counts[r["status"]] = r["c"]
        return {"notifications": out, "counts": counts}

    def _get(self, nid: int):
        row = self.conn.execute("SELECT * FROM notification WHERE id = ?", (nid,)).fetchone()
        if row is None:
            raise ValidationError("알림을 찾을 수 없습니다.")
        if not self.user.is_director and row["created_by"] != self.user.id:
            raise PermissionDenied("본인이 만든 알림만 처리할 수 있습니다.")
        return row

    def set_status(self, nid: int, status: str, error: str = "") -> None:
        self._get(nid)
        if status not in STATUSES:
            raise ValidationError("상태가 올바르지 않습니다.")
        error = (error or "").strip()[:200] if status == "실패" else ""
        with self.conn:
            self.conn.execute("UPDATE notification SET status = ?, error = ?, sent_at = ? WHERE id = ?",
                              (status, error, now_str() if status == "발송완료" else None, nid))
            self._log("notification.status", f"notification:{nid}", status)

    def update_body(self, nid: int, body: str) -> None:
        row = self._get(nid)
        if row["status"] == "발송완료":
            raise ValidationError("발송 완료된 알림의 문구는 수정할 수 없습니다.")
        body = (body or "").strip()
        if not body:
            raise ValidationError("문구를 입력하십시오.")
        if len(body) > BODY_LIMIT:
            raise ValidationError(f"문구는 {BODY_LIMIT}자 이내로 입력하십시오.")
        with self.conn:
            self.conn.execute("UPDATE notification SET body = ? WHERE id = ?", (body, nid))
            self._log("notification.body", f"notification:{nid}")

    def delete(self, nid: int) -> None:
        row = self._get(nid)
        if row["status"] == "발송완료":
            raise ValidationError("발송 완료된 알림은 이력으로 보관되어 삭제할 수 없습니다.")
        with self.conn:
            self.conn.execute("DELETE FROM notification WHERE id = ?", (nid,))
            self._log("notification.delete", f"notification:{nid}")

    def dispatch(self, nid: int) -> None:
        """자동 발송 채널(문자·알림톡 등)을 연동했을 때 사용한다. 수동 채널은 호출할 수 없다."""
        row = self._get(nid)
        channel = get_channel(row["channel"])
        if not channel.auto_send:
            raise ValidationError("수동 채널은 직접 발송한 뒤 '발송 완료'로 처리하십시오.")
        data = dict(row)
        data["recipients"] = json.loads(data.pop("recipients_json"))
        try:
            channel.send(data)
        except ChannelError as exc:
            self.set_status(nid, "실패", str(exc))
            return
        self.set_status(nid, "발송완료")
