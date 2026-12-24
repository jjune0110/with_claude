"""동명이인 구분 표시: 이름 → 이름(학년) → 이름(학년-A/B). 학교 등 개인정보는 사용하지 않는다."""
import unittest

from app.db.database import connect
from app.services.attendance import AttendanceService
from app.services.auth import AuthService
from app.services.billing import BillingService
from app.services.grades import GradeService
from app.services.history import HistoryService
from app.services.notifications import NotificationService
from app.services.registry import Registry

DAY = "2026-04-06"


class LabelBase(unittest.TestCase):
    def setUp(self):
        self.conn = connect(":memory:")
        auth = AuthService(self.conn)
        self.boss = auth.create_first_director("원장", "1234")
        self.t1 = auth.create_user(self.boss, "김강사", "강사", "1111")
        self.reg = Registry(self.conn, self.boss)
        self.math = self.reg.create_class("수학", "정규", "", "", 150000)
        self.reg.set_teachers(self.math, [self.t1.id])

    def labels(self):
        return {r["id"]: r["label"] for r in self.reg.list_students()}


class LabelRules(LabelBase):
    def test_rules(self):
        a = self.reg.create_student("김민수", "중1", None)
        self.assertEqual(self.labels()[a], "김민수")                          # 유일하면 이름 그대로
        b = self.reg.create_student("김민수", "중2", None)
        self.assertEqual((self.labels()[a], self.labels()[b]), ("김민수(중1)", "김민수(중2)"))
        c = self.reg.create_student("김민수", "중1", None)
        self.assertEqual((self.labels()[a], self.labels()[b], self.labels()[c]),
                         ("김민수(중1-A)", "김민수(중2)", "김민수(중1-B)"))   # 이름·학년 동일 → 등록 순서대로 A·B
        d = self.reg.create_student("김민수", "중1", None)
        self.assertEqual(self.labels()[d], "김민수(중1-C)")
        e = self.reg.create_student("김민수", "", None)
        self.assertEqual(self.labels()[e], "김민수(학년 없음)")
        f = self.reg.create_student("김민수", "", None)
        self.assertEqual((self.labels()[e], self.labels()[f]), ("김민수(A)", "김민수(B)"))

    def test_label_follows_changes(self):
        a = self.reg.create_student("박철수", "초3", None)
        b = self.reg.create_student("박철수", "초3", None)
        self.assertEqual(self.labels()[b], "박철수(초3-B)")
        self.reg.delete_student(a)
        self.assertEqual(self.labels()[b], "박철수")                          # 짝이 없어지면 원래 이름
        self.reg.update_student(b, "박철수", "초4", None)
        self.assertEqual(self.labels()[b], "박철수")
        self.assertEqual([r["label"] for r in self.reg.list_students("철수")], ["박철수"])

    def test_school_not_used(self):
        a = self.reg.create_student("최하나", "중1", None)
        b = self.reg.create_student("최하나", "중1", None)
        self.reg.save_private(a, "010", "주소", "가나중")
        self.reg.save_private(b, "010", "주소", "다라중")
        self.assertEqual(sorted(self.labels().values()), ["최하나(중1-A)", "최하나(중1-B)"])
        self.assertNotIn("가나중", str(self.labels()))


class LabelsAppearInScreens(LabelBase):
    def setUp(self):
        super().setUp()
        self.fam1 = self.reg.create_family("김가족")
        self.fam2 = self.reg.create_family("박가족")
        for fam, phone in ((self.fam1, "010-1111-1111"), (self.fam2, "010-2222-2222")):
            self.reg.add_guardian(fam, "보호자", "어머니", phone)
        self.a = self.reg.create_student("김민수", "중1", self.fam1)
        self.b = self.reg.create_student("김민수", "중1", self.fam2)
        self.ea = self.reg.enroll(self.a, self.math, "2026-03-02")
        self.eb = self.reg.enroll(self.b, self.math, "2026-03-02")

    def test_attendance_grades_billing(self):
        sheet = AttendanceService(self.conn, self.boss).sheet(self.math, DAY)
        self.assertEqual([r["student_label"] for r in sheet["rows"]], ["김민수(중1-A)", "김민수(중1-B)"])
        self.assertEqual([r["student_name"] for r in sheet["rows"]], ["김민수", "김민수"])
        g = GradeService(self.conn, self.boss)
        self.assertEqual([r["student_label"] for r in g.roster(self.math, DAY)], ["김민수(중1-A)", "김민수(중1-B)"])
        g.add_scores(self.math, DAY, "평가", "100", {str(self.ea): "90", str(self.eb): "80"})
        self.assertEqual(sorted(r["student_label"] for r in g.list_records(self.math)["records"]), ["김민수(중1-A)", "김민수(중1-B)"])
        b = BillingService(self.conn, self.boss)
        self.assertEqual([r["student_label"] for r in b.preview_month("2026-04")], ["김민수(중1-A)", "김민수(중1-B)"])
        b.generate_month("2026-04", [self.ea, self.eb])
        self.assertEqual([i["student_label"] for i in b.list_invoices(month="2026-04")["invoices"]], ["김민수(중1-A)", "김민수(중1-B)"])

    def test_unpaid_without_family_is_distinguishable(self):
        x = self.reg.create_student("최하나", "초3", None)
        y = self.reg.create_student("최하나", "초3", None)
        ex, ey = self.reg.enroll(x, self.math, "2026-03-02"), self.reg.enroll(y, self.math, "2026-03-02")
        b = BillingService(self.conn, self.boss)
        b.generate_month("2026-04", [ex, ey])
        labels = sorted(g["label"] for g in b.unpaid_summary()["groups"] if "최하나" in g["label"])
        self.assertEqual(labels, ["최하나(초3-A)", "최하나(초3-B)"])

    def test_notice_staff_view_uses_label_but_parent_message_uses_real_name(self):
        x = self.reg.create_student("최하나", "초3", None)
        y = self.reg.create_student("최하나", "초3", None)
        ex, ey = self.reg.enroll(x, self.math, "2026-03-02"), self.reg.enroll(y, self.math, "2026-03-02")
        AttendanceService(self.conn, self.boss).save_sheet(self.math, DAY, [
            {"enrollment_id": self.ea, "status": "결석"}, {"enrollment_id": ex, "status": "결석"}, {"enrollment_id": ey, "status": "결석"}])
        items = NotificationService(self.conn, self.boss).preview("결석", DAY)
        by_title = {i["title"]: i for i in items}
        self.assertIn("김가족", by_title)
        self.assertEqual({"김가족", "최하나(초3-A)", "최하나(초3-B)"}, set(by_title))
        self.assertIn("김민수(중1-A)(수학)", by_title["김가족"]["detail"])            # 직원 화면: 구분 표시
        self.assertIn("김민수(수학)", by_title["김가족"]["message"])                  # 학부모 문구: 실제 이름
        for item in items:
            for marker in ("-A", "-B", "(중1)", "학년 없음"):
                self.assertNotIn(marker, item["message"])

    def test_history_target_uses_label(self):
        targets = [r["target"] for r in HistoryService(self.conn, self.boss).list(category="학생", limit=50)["rows"]]
        self.assertIn("학생 김민수(중1-A)", targets)


if __name__ == "__main__":
    unittest.main()
