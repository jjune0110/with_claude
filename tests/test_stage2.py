"""2단계 서비스 계층 점검: 출결, 성적·진도, 수납, 마이그레이션."""
import os
import sqlite3
import tempfile
import unittest
from datetime import date

from app.db.database import connect
from app.db.schema import MIGRATION_1, MIGRATIONS
from app.services.attendance import AttendanceService
from app.services.auth import AuthService
from app.services.billing import BillingService
from app.services.common import PermissionDenied, ValidationError
from app.services.grades import GradeService
from app.services.registry import Registry
from app.services.roster import active_on


class Base(unittest.TestCase):
    def setUp(self):
        self.conn = connect(":memory:")
        auth = AuthService(self.conn)
        self.boss = auth.create_first_director("원장", "1234")
        self.t1 = auth.create_user(self.boss, "김강사", "강사", "1111")
        self.t2 = auth.create_user(self.boss, "이강사", "강사", "2222")
        self.reg = Registry(self.conn, self.boss)
        self.math = self.reg.create_class("수학", "정규", "", "", 150000)
        self.eng = self.reg.create_class("영어", "정규", "", "", 120000)
        self.reg.set_teachers(self.math, [self.t1.id])
        self.reg.set_teachers(self.eng, [self.t2.id])
        self.fam = self.reg.create_family("김가족")
        self.s1 = self.reg.create_student("김민수", "중1", self.fam)
        self.s2 = self.reg.create_student("김민지", "초5", self.fam)
        self.s3 = self.reg.create_student("박철수", "중2", None)
        self.e1 = self.reg.enroll(self.s1, self.math, "2026-03-02")
        self.e2 = self.reg.enroll(self.s2, self.math, "2026-03-02")
        self.e3 = self.reg.enroll(self.s3, self.eng, "2026-03-02")

    def svc(self, cls, user):
        return cls(self.conn, user)


class RosterRules(unittest.TestCase):
    def test_active_on(self):
        self.assertFalse(active_on("수강중", "2026-03-02", "2026-03-02", "2026-03-01"))   # 시작 전
        self.assertTrue(active_on("수강중", "2026-03-02", "2026-03-02", "2026-03-02"))
        self.assertTrue(active_on("휴원", "2026-05-10", "2026-03-02", "2026-05-09"))      # 휴원 전날
        self.assertFalse(active_on("휴원", "2026-05-10", "2026-03-02", "2026-05-10"))
        self.assertFalse(active_on("종료", "2026-06-30", "2026-03-02", "2026-07-01"))


class AttendanceRules(Base):
    def test_teacher_scope_and_save(self):
        a1 = self.svc(AttendanceService, self.t1)
        sheet = a1.sheet(self.math, "2026-04-06")
        self.assertTrue(sheet["editable"])
        self.assertEqual([r["student_name"] for r in sheet["rows"]], ["김민수", "김민지"])
        a1.save_sheet(self.math, "2026-04-06", [
            {"enrollment_id": self.e1, "status": "출석"}, {"enrollment_id": self.e2, "status": "결석"}])
        self.assertEqual({r["status"] for r in a1.sheet(self.math, "2026-04-06")["rows"]}, {"출석", "결석"})
        # 다른 강사: 조회는 가능, 입력은 불가
        a2 = self.svc(AttendanceService, self.t2)
        other = a2.sheet(self.math, "2026-04-06")
        self.assertFalse(other["editable"])
        self.assertEqual(len(other["rows"]), 2)
        with self.assertRaises(PermissionDenied):
            a2.save_sheet(self.math, "2026-04-06", [{"enrollment_id": self.e1, "status": "출석"}])
        # 원장은 전체 수업 입력 가능
        self.svc(AttendanceService, self.boss).save_sheet(self.eng, "2026-04-06", [{"enrollment_id": self.e3, "status": "지각"}])

    def test_makeup_requires_date_and_clear(self):
        a = self.svc(AttendanceService, self.t1)
        with self.assertRaises(ValidationError):
            a.save_sheet(self.math, "2026-04-06", [{"enrollment_id": self.e1, "status": "보강완료"}])
        with self.assertRaises(ValidationError):
            a.save_sheet(self.math, "2026-04-06", [{"enrollment_id": self.e1, "status": "조퇴"}])
        with self.assertRaises(ValidationError):
            a.save_sheet(self.math, "2026-04-06", [{"enrollment_id": self.e3, "status": "출석"}])  # 다른 수업 수강생
        a.save_sheet(self.math, "2026-04-06", [{"enrollment_id": self.e1, "status": "보강완료", "makeup_date": "2026-04-10"}])
        row = a.sheet(self.math, "2026-04-06")["rows"][0]
        self.assertEqual((row["status"], row["makeup_date"]), ("보강완료", "2026-04-10"))
        res = a.save_sheet(self.math, "2026-04-06", [{"enrollment_id": self.e1, "status": ""}])   # 지우기
        self.assertEqual(res["cleared"], 1)
        self.assertEqual(a.sheet(self.math, "2026-04-06")["rows"][0]["status"], "")

    def test_roster_respects_leave_date(self):
        self.reg.set_status(self.e2, "휴원", "2026-05-10")
        a = self.svc(AttendanceService, self.t1)
        self.assertEqual(len(a.sheet(self.math, "2026-05-09")["rows"]), 2)
        self.assertEqual(len(a.sheet(self.math, "2026-05-11")["rows"]), 1)

    def test_history_counts(self):
        a = self.svc(AttendanceService, self.t1)
        for day, status in (("2026-04-01", "출석"), ("2026-04-08", "결석"), ("2026-04-15", "출석")):
            a.save_sheet(self.math, day, [{"enrollment_id": self.e1, "status": status}])
        h = a.student_history(self.s1, today=date(2026, 4, 20))
        self.assertEqual(h["counts"]["출석"], 2)
        self.assertEqual(h["counts"]["결석"], 1)
        self.assertEqual(h["recent"][0]["date"], "2026-04-15")


class GradeRules(Base):
    def test_scores_and_permissions(self):
        g = self.svc(GradeService, self.t1)
        n = g.add_scores(self.math, "2026-04-20", "4월 단원평가", "100", {str(self.e1): "85", str(self.e2): ""})
        self.assertEqual(n, 1)
        rec = g.list_records(self.math)["records"][0]
        self.assertEqual((rec["student_name"], rec["score"], rec["max_score"]), ("김민수", 85.0, 100.0))
        for bad in ({str(self.e1): "101"}, {str(self.e1): "abc"}, {str(self.e1): "-1"}, {}):
            with self.assertRaises(ValidationError):
                g.add_scores(self.math, "2026-04-20", "x", "100", bad)
        with self.assertRaises(ValidationError):
            g.add_scores(self.math, "2026-04-20", "x", "100", {str(self.e3): "50"})   # 다른 수업 수강생
        g2 = self.svc(GradeService, self.t2)
        self.assertEqual(len(g2.list_records(self.math)["records"]), 1)      # 조회는 가능
        with self.assertRaises(PermissionDenied):
            g2.add_scores(self.math, "2026-04-20", "x", "100", {str(self.e1): "50"})
        with self.assertRaises(PermissionDenied):
            g2.delete_record(rec["id"])
        g.update_record(rec["id"], "2026-04-21", "4월 단원평가(재)", "90", "100", "")
        self.assertEqual(g.list_records(self.math)["records"][0]["score"], 90.0)
        g.delete_record(rec["id"])
        self.assertEqual(g.list_records(self.math)["records"], [])

    def test_progress_all_or_one(self):
        g = self.svc(GradeService, self.t1)
        self.assertEqual(g.add_progress(self.math, "2026-04-20", "교재 p.45~60"), 2)
        self.assertEqual(g.add_progress(self.math, "2026-04-21", "오답 정리", self.e1), 1)
        with self.assertRaises(ValidationError):
            g.add_progress(self.math, "2026-04-20", "   ")
        self.assertEqual(len(g.student_records(self.s1)), 2)
        self.assertEqual(len(g.student_records(self.s2)), 1)


class BillingRules(Base):
    def test_special_class_invoice_on_enroll(self):
        sp = self.reg.create_class("방학 특강", "특강", "2026-07-20", "2026-08-20", 300000)
        eid = self.reg.enroll(self.s1, sp, "2026-07-20")
        inv = BillingService(self.conn, self.boss).list_invoices(month="2026-07")["invoices"]
        self.assertEqual([(i["type"], i["final_amount"], i["status"]) for i in inv], [("특강", 300000, "미납")])
        self.reg.remove_enrollment(eid)        # 미납 청구는 함께 삭제
        self.assertEqual(BillingService(self.conn, self.boss).list_invoices()["invoices"], [])

    def test_month_preview_rules(self):
        self.reg.set_status(self.e2, "휴원", "2026-04-15")     # 4월 중 휴원
        self.reg.set_status(self.e3, "종료", "2026-03-20")     # 3월 중 종료
        b = BillingService(self.conn, self.boss)
        april = {r["student_name"]: r for r in b.preview_month("2026-04")}
        self.assertIn("김민수", april)
        self.assertIn("월 중 휴원", april["김민지"]["note"])
        self.assertNotIn("박철수", april)                      # 3월 종료 → 4월 제외
        march = {r["student_name"] for r in b.preview_month("2026-03")}
        self.assertEqual(march, {"김민수", "김민지", "박철수"})
        self.assertEqual(b.preview_month("2026-02"), [])       # 시작 전

    def test_generate_and_duplicates(self):
        b = BillingService(self.conn, self.boss)
        ids = [r["enrollment_id"] for r in b.preview_month("2026-04")]
        self.assertEqual(b.generate_month("2026-04", ids), {"created": 3, "skipped": 0})
        self.assertEqual(b.generate_month("2026-04", ids), {"created": 0, "skipped": 3})
        self.assertTrue(all(r["billed"] for r in b.preview_month("2026-04")))
        totals = b.list_invoices(month="2026-04")["totals"]
        self.assertEqual((totals["count"], totals["billed"], totals["unpaid"]), (3, 150000 * 2 + 120000, 420000))
        with self.assertRaises(ValidationError):
            b.generate_month("2026-04", [])
        with self.assertRaises(ValidationError):
            b.generate_month("2026-4", ids)
        # 청구 후 수업 금액을 바꿔도 기존 청구는 유지
        self.reg.update_class(self.math, "수학", "정규", "", "", 200000)
        self.assertEqual(b.list_invoices(month="2026-04", keyword="김민수")["invoices"][0]["amount"], 150000)

    def test_adjust_pay_delete(self):
        b = BillingService(self.conn, self.boss)
        b.generate_month("2026-04", [self.e1])
        inv = b.list_invoices()["invoices"][0]
        with self.assertRaises(ValidationError):
            b.adjust(inv["id"], "-10000", "")                  # 사유 필수
        with self.assertRaises(ValidationError):
            b.adjust(inv["id"], "-999999", "과다 감액")          # 0원 미만
        with self.assertRaises(ValidationError):
            b.adjust(inv["id"], "abc", "x")
        b.adjust(inv["id"], "-10000", "형제 감면")
        row = b.list_invoices()["invoices"][0]
        self.assertEqual((row["amount"], row["adjust_amount"], row["final_amount"], row["adjusted_by"]), (150000, -10000, 140000, "원장"))
        b.mark_paid(inv["id"], "2026-04-05")
        with self.assertRaises(ValidationError):
            b.adjust(inv["id"], "0", "")                       # 납부 건 조정 불가
        with self.assertRaises(ValidationError):
            b.delete_invoice(inv["id"])
        with self.assertRaises(ValidationError):
            b.mark_paid(inv["id"], "2026-04-06")
        with self.assertRaises(ValidationError):
            self.reg.remove_enrollment(self.e1)                # 납부 청구 있으면 수강 삭제 불가
        b.cancel_paid(inv["id"])
        b.adjust(inv["id"], "0", "")                           # 조정 해제
        self.assertEqual(b.list_invoices()["invoices"][0]["final_amount"], 150000)
        b.delete_invoice(inv["id"])
        self.assertEqual(b.list_invoices()["invoices"], [])

    def test_unpaid_summary_by_family(self):
        b = BillingService(self.conn, self.boss)
        b.generate_month("2026-03", [self.e1, self.e2, self.e3])
        b.generate_month("2026-04", [self.e1, self.e2])
        paid = next(i for i in b.list_invoices(month="2026-03", keyword="김민지")["invoices"])
        b.mark_paid(paid["id"], "2026-03-10")
        summary = b.unpaid_summary()
        by = {g["label"]: g for g in summary["groups"]}
        self.assertTrue(by["김가족"]["is_family"])
        self.assertEqual((by["김가족"]["count"], by["김가족"]["total"], by["김가족"]["oldest_month"]), (3, 450000, "2026-03"))
        self.assertFalse(by["박철수"]["is_family"])
        self.assertEqual(summary["total"], 450000 + 120000)
        self.assertEqual(b.student_unpaid(self.s1), {"count": 2, "total": 300000})

    def test_teacher_denied_everywhere(self):
        t = BillingService(self.conn, self.t1)
        for call in (lambda: t.preview_month("2026-04"), lambda: t.list_invoices(), lambda: t.unpaid_summary(),
                     lambda: t.generate_month("2026-04", [self.e1]), lambda: t.mark_paid(1, "2026-04-01"),
                     lambda: t.adjust(1, "0", ""), lambda: t.delete_invoice(1), lambda: t.student_unpaid(self.s1)):
            with self.assertRaises(PermissionDenied):
                call()

    def test_enrollment_removal_guards(self):
        self.svc(AttendanceService, self.t1).save_sheet(self.math, "2026-04-06", [{"enrollment_id": self.e1, "status": "출석"}])
        with self.assertRaises(ValidationError):
            self.reg.remove_enrollment(self.e1)               # 출결 기록 있음
        self.svc(GradeService, self.t2).add_scores(self.eng, "2026-04-06", "t", "100", {str(self.e3): "80"})
        with self.assertRaises(ValidationError):
            self.reg.remove_enrollment(self.e3)               # 성적 기록 있음


class MigrationTest(unittest.TestCase):
    def test_upgrade_from_stage1_keeps_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "old.db")
            raw = sqlite3.connect(path)
            raw.executescript(MIGRATION_1)
            raw.execute("PRAGMA user_version = 1")
            raw.execute("INSERT INTO user(name, role, pin_hash) VALUES ('원장', '원장', 'x')")
            raw.execute("INSERT INTO family(name) VALUES ('기존가족')")
            raw.commit()
            raw.close()
            conn = connect(path)
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], len(MIGRATIONS))
            self.assertEqual(conn.execute("SELECT name FROM family").fetchone()[0], "기존가족")
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertTrue({"attendance", "grade_record", "invoice", "notification", "notification_template"} <= tables)
            conn.close()


if __name__ == "__main__":
    unittest.main()
