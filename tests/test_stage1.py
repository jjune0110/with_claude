"""1단계 서비스 계층 점검 (표준 unittest, Windows/Linux 공통).

실행: 프로그램 폴더에서  python -m unittest discover -s tests -t . -v
"""
import unittest
from datetime import date

from app.db.database import connect
from app.services import settings
from app.services.auth import AuthError, AuthService, hash_pin, verify_pin
from app.services.common import PermissionDenied, ValidationError, add_months
from app.services.permissions import PermissionService
from app.services.registry import Registry


class Base(unittest.TestCase):
    def setUp(self):
        self.conn = connect(":memory:")
        self.auth = AuthService(self.conn)
        self.boss = self.auth.create_first_director("원장", "1234")
        self.t1 = self.auth.create_user(self.boss, "김강사", "강사", "1111")
        self.t2 = self.auth.create_user(self.boss, "이강사", "강사", "2222")
        self.reg = Registry(self.conn, self.boss)
        self.perm = PermissionService(self.conn)
        self.math = self.reg.create_class("수학", "정규", "", "", 150000)
        self.eng = self.reg.create_class("영어", "정규", "", "", 120000)
        self.reg.set_teachers(self.math, [self.t1.id])
        self.reg.set_teachers(self.eng, [self.t2.id])
        self.fam = self.reg.create_family("김씨 가족")
        self.s1 = self.reg.create_student("김민수", "중1", self.fam)
        self.s2 = self.reg.create_student("김민지", "초5", self.fam)

    def view(self, user, sid, today):
        return self.perm.can_view_private(user, sid, today)


class PermissionRules(Base):
    def test_director_always(self):
        self.assertTrue(self.view(self.boss, self.s1, date(2030, 1, 1)))

    def test_active_enrollment_only_that_teacher(self):
        self.reg.enroll(self.s1, self.math, "2026-03-02")
        self.assertTrue(self.view(self.t1, self.s1, date(2026, 6, 1)))
        self.assertFalse(self.view(self.t2, self.s1, date(2026, 6, 1)))
        self.assertFalse(self.view(self.t1, self.s2, date(2026, 6, 1)))

    def test_leave_grace_3_months_boundary(self):
        eid = self.reg.enroll(self.s1, self.math, "2026-01-01")
        self.reg.set_status(eid, "휴원", "2026-01-31")
        self.assertTrue(self.view(self.t1, self.s1, date(2026, 4, 30)))   # 1/31 + 3개월 = 4/30
        self.assertFalse(self.view(self.t1, self.s1, date(2026, 5, 1)))

    def test_end_grace_1_month_boundary(self):
        eid = self.reg.enroll(self.s1, self.math, "2026-01-01")
        self.reg.set_status(eid, "종료", "2026-02-10")
        self.assertTrue(self.view(self.t1, self.s1, date(2026, 3, 10)))
        self.assertFalse(self.view(self.t1, self.s1, date(2026, 3, 11)))

    def test_return_from_leave_resets_period(self):
        eid = self.reg.enroll(self.s1, self.math, "2026-01-01")
        self.reg.set_status(eid, "휴원", "2026-01-10")
        self.assertFalse(self.view(self.t1, self.s1, date(2026, 6, 1)))
        self.reg.set_status(eid, "수강중", "2026-06-01")
        self.assertTrue(self.view(self.t1, self.s1, date(2026, 12, 1)))

    def test_any_class_is_enough(self):
        e1 = self.reg.enroll(self.s1, self.math, "2026-01-01")
        self.reg.enroll(self.s1, self.eng, "2026-01-01")
        self.reg.set_status(e1, "종료", "2026-02-01")
        today = date(2026, 9, 1)
        self.assertFalse(self.view(self.t1, self.s1, today))   # 수학: 유예 만료
        self.assertTrue(self.view(self.t2, self.s1, today))    # 영어: 수강중

    def test_special_lecture_auto_ends(self):
        sp = self.reg.create_class("방학 특강", "특강", "2026-07-20", "2026-08-20", 300000)
        self.reg.set_teachers(sp, [self.t1.id])
        self.reg.enroll(self.s2, sp, "2026-07-20")
        self.assertTrue(self.view(self.t1, self.s2, date(2026, 8, 20)))
        self.assertTrue(self.view(self.t1, self.s2, date(2026, 9, 20)))   # 종료일 + 1개월
        self.assertFalse(self.view(self.t1, self.s2, date(2026, 9, 21)))

    def test_settings_apply_immediately(self):
        eid = self.reg.enroll(self.s1, self.math, "2026-01-01")
        self.reg.set_status(eid, "종료", "2026-02-10")
        self.assertFalse(self.view(self.t1, self.s1, date(2026, 4, 1)))
        settings.set_int(self.conn, self.boss, "grace_end_months", "3")
        self.assertTrue(self.view(self.t1, self.s1, date(2026, 4, 1)))

    def test_family_visibility(self):
        self.reg.enroll(self.s1, self.math, "2026-03-02")
        today = date(2026, 6, 1)
        self.assertTrue(self.perm.can_view_family(self.t1, self.fam, today))
        self.assertFalse(self.perm.can_view_family(self.t2, self.fam, today))


class RegistryRules(Base):
    def test_teacher_cannot_edit(self):
        r = Registry(self.conn, self.t1)
        with self.assertRaises(PermissionDenied):
            r.create_student("신입", "초1", None)
        with self.assertRaises(PermissionDenied):
            r.save_private(self.s1, "010", "주소", "학교")
        with self.assertRaises(PermissionDenied):
            r.list_classes()  # 금액 포함 → 원장 전용

    def test_private_data_guarded(self):
        self.reg.save_private(self.s1, "010-1111-2222", "서울", "가나중")
        self.reg.enroll(self.s1, self.math, "2026-03-02")
        self.assertEqual(Registry(self.conn, self.t1).get_private(self.s1)["phone"], "010-1111-2222")
        with self.assertRaises(PermissionDenied):
            Registry(self.conn, self.t2).get_private(self.s1)
        # 수업정보는 누구나 열람
        self.assertEqual(len(Registry(self.conn, self.t2).list_students()), 2)

    def test_memo_limit_and_history(self):
        self.reg.enroll(self.s1, self.math, "2026-03-02")
        r = Registry(self.conn, self.t1)
        r.update_memo(self.fam, "평일 저녁 연락 선호")
        info = r.get_family(self.fam)
        self.assertEqual(info["memo_updated_by"], "김강사")
        with self.assertRaises(ValidationError):
            r.update_memo(self.fam, "가" * 501)
        with self.assertRaises(PermissionDenied):
            Registry(self.conn, self.t2).update_memo(self.fam, "x")

    def test_special_class_requires_dates(self):
        with self.assertRaises(ValidationError):
            self.reg.create_class("특강", "특강", "", "", 100000)
        with self.assertRaises(ValidationError):
            self.reg.create_class("특강", "특강", "2026-08-20", "2026-07-20", 100000)

    def test_delete_guards(self):
        self.reg.enroll(self.s1, self.math, "2026-03-02")
        with self.assertRaises(ValidationError):
            self.reg.delete_student(self.s1)
        with self.assertRaises(ValidationError):
            self.reg.delete_class(self.math)
        with self.assertRaises(ValidationError):
            self.reg.delete_family(self.fam)

    def test_duplicate_enrollment(self):
        self.reg.enroll(self.s1, self.math, "2026-03-02")
        with self.assertRaises(ValidationError):
            self.reg.enroll(self.s1, self.math, "2026-04-01")

    def test_audit_does_not_store_private_values(self):
        self.reg.save_private(self.s1, "010-9999-9999", "비밀주소", "학교")
        rows = self.conn.execute("SELECT action, target, detail FROM audit_log").fetchall()
        self.assertTrue(any(r["action"] == "student.private.update" for r in rows))
        self.assertFalse(any("010-9999" in (r["detail"] + r["target"]) for r in rows))


class AuthRules(Base):
    def test_pin_hash(self):
        h = hash_pin("1234")
        self.assertTrue(verify_pin("1234", h))
        self.assertFalse(verify_pin("1235", h))
        self.assertNotIn("1234", h)

    def test_pin_format(self):
        with self.assertRaises(ValidationError):
            self.auth.create_user(self.boss, "새강사", "강사", "12")
        with self.assertRaises(ValidationError):
            self.auth.create_user(self.boss, "새강사", "강사", "abcd")

    def test_login_throttle(self):
        for _ in range(5):
            with self.assertRaises(AuthError):
                self.auth.login(self.t1.id, "0000")
        with self.assertRaises(AuthError) as ctx:
            self.auth.login(self.t1.id, "1111")   # 올바른 PIN이어도 잠금 중
        self.assertIn("후 다시", str(ctx.exception))

    def test_deactivate_rules(self):
        with self.assertRaises(ValidationError):
            self.auth.set_active(self.boss, self.boss.id, False)
        self.auth.set_active(self.boss, self.t1.id, False)
        with self.assertRaises(AuthError):
            self.auth.login(self.t1.id, "1111")
        with self.assertRaises(PermissionDenied):
            self.auth.create_user(self.t2, "x", "강사", "1234")

    def test_add_months_clamp(self):
        self.assertEqual(add_months(date(2026, 1, 31), 1), date(2026, 2, 28))


if __name__ == "__main__":
    unittest.main()
