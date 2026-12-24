"""수납 (원장 전용). 정규=월 청구(미리보기 후 생성), 특강=등록 시 1회 청구, 수동 조정, 납부 처리, 미납 조회."""
from __future__ import annotations

import calendar
import re
from datetime import date

from . import audit
from .common import PermissionDenied, ValidationError, normalize_date, now_str

MONTH_RE = re.compile(r"^(20\d\d|21\d\d)-(0[1-9]|1[0-2])$")
STATUSES = ("미납", "납부")


def normalize_month(text) -> str:
    text = (text or "").strip()
    if not MONTH_RE.match(text):
        raise ValidationError("청구월은 YYYY-MM 형식으로 입력하십시오. (예: 2026-03)")
    return text


def month_bounds(month: str):
    year, mon = int(month[:4]), int(month[5:])
    return date(year, mon, 1).isoformat(), date(year, mon, calendar.monthrange(year, mon)[1]).isoformat()


def create_special_invoice(conn, user_id, enrollment_id: int, fee: int, start_date: str) -> int:
    """특강 등록 시 같은 트랜잭션 안에서 총액 1회 청구를 만든다 (Registry.enroll 에서 호출)."""
    cur = conn.execute(
        """INSERT INTO invoice(enrollment_id, type, billing_month, amount, final_amount, created_at)
           VALUES (?, '특강', ?, ?, ?, ?)""", (enrollment_id, start_date[:7], fee, fee, now_str()))
    audit.log(conn, user_id, "invoice.create", f"invoice:{cur.lastrowid}", "특강 등록 청구")
    return cur.lastrowid


class BillingService:
    def __init__(self, conn, user):
        self.conn = conn
        self.user = user

    def _require_director(self) -> None:
        if not self.user.is_director:
            raise PermissionDenied("수납은 원장만 볼 수 있습니다.")

    def _log(self, action: str, target: str = "", detail: str = "") -> None:
        audit.log(self.conn, self.user.id, action, target, detail)

    # ---------- 월 청구 ----------
    def preview_month(self, month: str):
        """청구 대상 후보. 이미 청구된 건은 billed=True 로 표시한다.

        규칙: 정규 수업의 수강 중 건 + (휴원·종료이더라도 상태 변경일이 해당 월 1일 이후인 건).
        상태 변경 이력은 보관하지 않으므로, 월 중 변경·시작 건은 비고로 알리고 필요 시 금액 조정을 쓴다.
        """
        self._require_director()
        month = normalize_month(month)
        first, last = month_bounds(month)
        rows = self.conn.execute(
            """SELECT e.id AS enrollment_id, e.status, e.status_changed_at, e.start_date,
                      s.id AS student_id, s.name AS student_name, l.label AS student_label, c.id AS class_id, c.name AS class_name, c.fee,
                      EXISTS(SELECT 1 FROM invoice i WHERE i.enrollment_id = e.id
                                AND i.type = '월' AND i.billing_month = ?) AS billed
                 FROM enrollment e JOIN student s ON s.id = e.student_id JOIN student_label l ON l.student_id = s.id
                 JOIN class c ON c.id = e.class_id
                WHERE c.type = '정규' ORDER BY s.name, s.id, c.name""", (month,)).fetchall()
        out = []
        for r in rows:
            if r["start_date"] > last:
                continue
            if r["status"] != "수강중" and r["status_changed_at"] < first:
                continue
            notes = []
            if first <= r["start_date"] <= last:
                notes.append(f"월 중 수강 시작({r['start_date']})")
            if r["status"] != "수강중" and first <= r["status_changed_at"] <= last:
                notes.append(f"월 중 {r['status']}({r['status_changed_at']})")
            out.append({**{k: r[k] for k in ("enrollment_id", "student_id", "student_name", "student_label", "class_id", "class_name", "fee")},
                        "status": r["status"], "billed": bool(r["billed"]),
                        "note": " / ".join(notes) + (" - 필요 시 금액 조정" if notes else "")})
        return out

    def generate_month(self, month: str, enrollment_ids) -> dict:
        self._require_director()
        month = normalize_month(month)
        if not isinstance(enrollment_ids, list) or not enrollment_ids:
            raise ValidationError("청구할 대상을 선택하십시오.")
        candidates = {r["enrollment_id"]: r for r in self.preview_month(month)}
        created = skipped = 0
        with self.conn:
            for raw in enrollment_ids:
                try:
                    row = candidates.get(int(raw))
                except (TypeError, ValueError):
                    raise ValidationError("잘못된 요청입니다.") from None
                if row is None:
                    raise ValidationError("청구 대상이 아닌 수강이 포함되어 있습니다. 미리보기를 다시 확인하십시오.")
                if row["billed"]:
                    skipped += 1
                    continue
                self.conn.execute(
                    """INSERT INTO invoice(enrollment_id, type, billing_month, amount, final_amount, created_at)
                       VALUES (?, '월', ?, ?, ?, ?)""", (row["enrollment_id"], month, row["fee"], row["fee"], now_str()))
                created += 1
            self._log("invoice.generate", month, f"{created}건 생성 / {skipped}건 중복 제외")
        return {"created": created, "skipped": skipped}

    # ---------- 조회 ----------
    def list_invoices(self, month=None, status=None, keyword=None):
        self._require_director()
        where, params = [], []
        if month:
            where.append("i.billing_month = ?")
            params.append(normalize_month(month))
        if status:
            if status not in STATUSES:
                raise ValidationError("상태가 올바르지 않습니다.")
            where.append("i.status = ?")
            params.append(status)
        if keyword and keyword.strip():
            where.append("s.name LIKE ?")
            params.append(f"%{keyword.strip()}%")
        sql = """SELECT i.id, i.type, i.billing_month, i.amount, i.adjust_amount, i.adjust_reason, i.final_amount,
                        i.status, i.paid_date, i.adjusted_at, ua.name AS adjusted_by,
                        s.id AS student_id, s.name AS student_name, l.label AS student_label, c.name AS class_name
                   FROM invoice i JOIN enrollment e ON e.id = i.enrollment_id
                   JOIN student s ON s.id = e.student_id JOIN student_label l ON l.student_id = s.id
                   JOIN class c ON c.id = e.class_id
                   LEFT JOIN user ua ON ua.id = i.adjusted_by"""
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY i.billing_month DESC, s.name, s.id, c.name, i.id"
        rows = [dict(r) for r in self.conn.execute(sql, params)]
        totals = {"count": len(rows), "billed": 0, "paid": 0, "unpaid": 0}
        for r in rows:
            totals["billed"] += r["final_amount"]
            totals["paid" if r["status"] == "납부" else "unpaid"] += r["final_amount"]
        return {"invoices": rows, "totals": totals}

    def unpaid_summary(self) -> dict:
        """미납을 가족 단위로 합산한다. 가족이 없는 학생은 학생 단위로 묶는다."""
        self._require_director()
        rows = self.conn.execute(
            """SELECT i.id, i.type, i.billing_month, i.final_amount, s.id AS student_id, s.name AS student_name, l.label AS student_label,
                      s.family_id, f.name AS family_name, c.name AS class_name
                 FROM invoice i JOIN enrollment e ON e.id = i.enrollment_id JOIN student s ON s.id = e.student_id
                 JOIN student_label l ON l.student_id = s.id
                 JOIN class c ON c.id = e.class_id LEFT JOIN family f ON f.id = s.family_id
                WHERE i.status = '미납' ORDER BY i.billing_month, s.name, c.name""").fetchall()
        groups: dict = {}
        for r in rows:
            key = f"f{r['family_id']}" if r["family_id"] else f"s{r['student_id']}"
            group = groups.setdefault(key, {
                "key": key, "is_family": bool(r["family_id"]),
                "label": r["family_name"] if r["family_id"] else r["student_label"],
                "total": 0, "count": 0, "oldest_month": r["billing_month"], "items": []})
            group["total"] += r["final_amount"]
            group["count"] += 1
            group["items"].append({"id": r["id"], "student_name": r["student_name"], "student_label": r["student_label"],
                                   "class_name": r["class_name"],
                                   "type": r["type"], "billing_month": r["billing_month"], "final_amount": r["final_amount"]})
        ordered = sorted(groups.values(), key=lambda g: (-g["total"], g["label"]))
        return {"groups": ordered, "total": sum(g["total"] for g in ordered), "count": sum(g["count"] for g in ordered)}

    def student_unpaid(self, student_id: int) -> dict:
        self._require_director()
        row = self.conn.execute(
            """SELECT COUNT(*) AS n, COALESCE(SUM(i.final_amount), 0) AS total FROM invoice i
                 JOIN enrollment e ON e.id = i.enrollment_id
                WHERE e.student_id = ? AND i.status = '미납'""", (student_id,)).fetchone()
        return {"count": row["n"], "total": row["total"]}

    # ---------- 납부·조정 ----------
    def _invoice(self, invoice_id: int):
        row = self.conn.execute("SELECT * FROM invoice WHERE id = ?", (invoice_id,)).fetchone()
        if row is None:
            raise ValidationError("청구 내역을 찾을 수 없습니다.")
        return row

    def mark_paid(self, invoice_id: int, paid_date) -> None:
        self._require_director()
        inv = self._invoice(invoice_id)
        if inv["status"] == "납부":
            raise ValidationError("이미 납부 처리된 청구입니다.")
        paid = normalize_date(paid_date)
        with self.conn:
            self.conn.execute("UPDATE invoice SET status = '납부', paid_date = ? WHERE id = ?", (paid, invoice_id))
            self._log("invoice.paid", f"invoice:{invoice_id}", paid)

    def cancel_paid(self, invoice_id: int) -> None:
        self._require_director()
        if self._invoice(invoice_id)["status"] != "납부":
            raise ValidationError("납부 처리된 청구가 아닙니다.")
        with self.conn:
            self.conn.execute("UPDATE invoice SET status = '미납', paid_date = NULL WHERE id = ?", (invoice_id,))
            self._log("invoice.unpaid", f"invoice:{invoice_id}")

    def adjust(self, invoice_id: int, adjust_amount, reason) -> None:
        """수동 조정. 감액은 음수, 가산은 양수. 조정 금액이 0이 아니면 사유가 필수이며 미납 건만 조정할 수 있다."""
        self._require_director()
        inv = self._invoice(invoice_id)
        if inv["status"] != "미납":
            raise ValidationError("납부 처리된 청구는 조정할 수 없습니다. 납부를 취소한 뒤 조정하십시오.")
        try:
            amount = int(str(adjust_amount).replace(",", "").replace(" ", "").strip() or "0")
        except ValueError:
            raise ValidationError("조정 금액: 정수로 입력하십시오. (감액은 -10000 처럼 음수)") from None
        reason = (reason or "").strip()
        if len(reason) > 100:
            raise ValidationError("사유: 100자 이내로 입력하십시오.")
        if amount != 0 and not reason:
            raise ValidationError("조정 사유를 입력하십시오.")
        final = inv["amount"] + amount
        if final < 0:
            raise ValidationError("조정 후 금액이 0원보다 작을 수 없습니다.")
        with self.conn:
            if amount == 0:
                self.conn.execute(
                    """UPDATE invoice SET adjust_amount = 0, adjust_reason = '', final_amount = amount,
                              adjusted_by = NULL, adjusted_at = NULL WHERE id = ?""", (invoice_id,))
            else:
                self.conn.execute(
                    """UPDATE invoice SET adjust_amount = ?, adjust_reason = ?, final_amount = ?,
                              adjusted_by = ?, adjusted_at = ? WHERE id = ?""",
                    (amount, reason, final, self.user.id, now_str(), invoice_id))
            self._log("invoice.adjust", f"invoice:{invoice_id}", f"{amount:+d}")

    def delete_invoice(self, invoice_id: int) -> None:
        self._require_director()
        if self._invoice(invoice_id)["status"] != "미납":
            raise ValidationError("납부 처리된 청구는 삭제할 수 없습니다. 납부를 취소한 뒤 삭제하십시오.")
        with self.conn:
            self.conn.execute("DELETE FROM invoice WHERE id = ?", (invoice_id,))
            self._log("invoice.delete", f"invoice:{invoice_id}")
