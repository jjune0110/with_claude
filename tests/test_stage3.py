"""3단계 서비스 계층 점검: 알림, 백업, 수정 이력, 설정."""
import os
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from app.db.database import connect
from app.notify import CHANNELS
from app.notify.base import Channel, ChannelError
from app.services import backup, settings
from app.services.attendance import AttendanceService
from app.services.auth import AuthService
from app.services.billing import BillingService
from app.services.common import PermissionDenied, ValidationError
from app.services.grades import GradeService
from app.services.history import HistoryService
from app.services.notifications import NotificationService, render
from app.services.registry import Registry

DAY = "2026-04-06"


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
        self.g1 = self.reg.add_guardian(self.fam, "김어머니", "어머니", "010-1111-2222")
        self.g2 = self.reg.add_guardian(self.fam, "김아버지", "아버지", "010-3333-4444")
        self.s1 = self.reg.create_student("김민수", "중1", self.fam)
        self.s2 = self.reg.create_student("김민지", "초5", self.fam)
        self.s3 = self.reg.create_student("박철수", "중2", None)
        self.e1 = self.reg.enroll(self.s1, self.math, "2026-03-02")
        self.e2 = self.reg.enroll(self.s2, self.eng, "2026-03-02")
        self.e3 = self.reg.enroll(self.s3, self.math, "2026-03-02")
        settings.set_text(self.conn, self.boss, "academy_name", "한빛학원")
        self.nb = NotificationService(self.conn, self.boss)
        self.n1 = NotificationService(self.conn, self.t1)
        self.n2 = NotificationService(self.conn, self.t2)

    def absent(self, *pairs):
        a = AttendanceService(self.conn, self.boss)
        for cls, eid in pairs:
            a.save_sheet(cls, DAY, [{"enrollment_id": eid, "status": "결석"}])


class TemplateAndRender(unittest.TestCase):
    def test_render_keeps_unknown(self):
        self.assertEqual(render("{가} {나} {다}", {"가": "1", "나": 2}), "1 2 {다}")


class AbsenceNotice(Base):
    def test_siblings_grouped_and_message(self):
        self.absent((self.math, self.e1), (self.eng, self.e2))
        items = self.nb.preview("결석", DAY)
        fam = next(i for i in items if i["title"] == "김가족")
        self.assertEqual(len(items), 1 + 0)            # 박철수는 출결 없음
        self.assertIn("김민수(수학)", fam["detail"])
        self.assertIn("김민지(영어)", fam["detail"])
        self.assertEqual(len(fam["recipients"]), 2)
        self.assertIn("한빛학원", fam["message"])
        self.assertIn("학부모님", fam["message"])      # 보호자 2명 → 학부모님
        self.assertTrue(fam["creatable"] and not fam["exists"])

    def test_contact_restricted_excluded(self):
        self.reg.update_guardian(self.g2, "김아버지", "아버지", "010-3333-4444", True)
        self.absent((self.math, self.e1))
        item = self.nb.preview("결석", DAY)[0]
        self.assertEqual([r["name"] for r in item["recipients"]], ["김어머니"])
        self.assertIn("김어머니님", item["message"])
        self.assertTrue(any("연락 제한" in w for w in item["warnings"]))
        self.reg.update_guardian(self.g1, "김어머니", "어머니", "010-1111-2222", True)
        item = self.nb.preview("결석", DAY)[0]
        self.assertFalse(item["creatable"])
        self.assertEqual(self.nb.generate("결석", [item["key"]], DAY), {"created": 0, "skipped": 1})

    def test_no_family_cannot_create(self):
        self.absent((self.math, self.e3))
        item = self.nb.preview("결석", DAY)[0]
        self.assertEqual(item["title"], "박철수")
        self.assertFalse(item["creatable"])

    def test_generate_and_no_duplicates(self):
        self.absent((self.math, self.e1))
        key = self.nb.preview("결석", DAY)[0]["key"]
        self.assertEqual(self.nb.generate("결석", [key], DAY), {"created": 1, "skipped": 0})
        self.assertEqual(self.nb.generate("결석", [key], DAY), {"created": 0, "skipped": 1})
        self.assertTrue(self.nb.preview("결석", DAY)[0]["exists"])
        with self.assertRaises(ValidationError):
            self.nb.generate("결석", ["결석:2026-04-06:f999"], DAY)      # 대상이 아닌 키
        with self.assertRaises(ValidationError):
            self.nb.generate("결석", [], DAY)
        listing = self.nb.list()
        self.assertEqual((listing["counts"]["대기"], len(listing["notifications"])), (1, 1))
        self.assertEqual(listing["notifications"][0]["channel"], "수동")
        # 삭제하면 다시 만들 수 있다
        self.nb.delete(listing["notifications"][0]["id"])
        self.assertEqual(self.nb.generate("결석", [key], DAY)["created"], 1)

    def test_teacher_scope(self):
        self.absent((self.math, self.e1), (self.eng, self.e2))
        self.assertEqual([i["detail"].split(" - ")[1] for i in self.n1.preview("결석", DAY)], ["김민수(수학)"])
        self.assertEqual([i["detail"].split(" - ")[1] for i in self.n2.preview("결석", DAY)], ["김민지(영어)"])
        with self.assertRaises(PermissionDenied):
            self.n2.preview("결석", DAY, class_id=self.math)
        # 강사가 만든 알림은 본인만 처리, 원장은 전체
        key = self.n1.preview("결석", DAY)[0]["key"]
        self.n1.generate("결석", [key], DAY)
        nid = self.n1.list()["notifications"][0]["id"]
        self.assertEqual(self.n2.list()["notifications"], [])
        with self.assertRaises(PermissionDenied):
            self.n2.set_status(nid, "발송완료")
        self.nb.set_status(nid, "발송완료")
        self.assertEqual(self.nb.list()["counts"]["발송완료"], 1)


class UnpaidAndScoreNotice(Base):
    def test_unpaid_family_total(self):
        BillingService(self.conn, self.boss).generate_month("2026-04", [self.e1, self.e2])
        item = next(i for i in self.nb.preview("미납") if i["title"] == "김가족")
        self.assertIn("합계 270,000원", item["message"])
        self.assertIn("- 김민수 수학 2026-04: 150,000원", item["message"])
        self.assertIn("- 김민지 영어 2026-04: 120,000원", item["message"])
        with self.assertRaises(PermissionDenied):
            self.n1.preview("미납")

    def test_score_notice(self):
        GradeService(self.conn, self.t1).add_scores(self.math, "2026-04-20", "4월 단원평가", "100", {str(self.e1): "88"})
        items = self.nb.preview("성적", class_id=self.math, date_from="2026-01-01")
        self.assertEqual(len(items), 1)
        self.assertIn("김민수 학생의 수학 4월 단원평가(2026-04-20) 결과는 88 / 100점 (88%)입니다.", items[0]["message"])
        self.assertEqual(len(self.n1.preview("성적", class_id=self.math, date_from="2026-01-01")), 1)
        with self.assertRaises(PermissionDenied):
            self.n2.preview("성적", class_id=self.math)
        with self.assertRaises(ValidationError):
            self.nb.preview("성적")


class Templates(Base):
    def test_template_rules(self):
        with self.assertRaises(ValidationError):
            self.nb.save_template("결석", "{학생} 결석")                # 결석 틀에 없는 항목
        with self.assertRaises(PermissionDenied):
            self.n1.save_template("결석", "x")
        self.nb.save_template("결석", "{학원명}: {날짜} {내역} 결석")
        self.assertFalse(self.nb.templates()["결석"]["is_default"])
        self.absent((self.math, self.e1))
        self.assertEqual(self.nb.preview("결석", DAY)[0]["message"], "한빛학원: 2026-04-06 김민수(수학) 결석")
        self.nb.save_template("결석", "")                              # 비우면 기본 문구
        self.assertTrue(self.nb.templates()["결석"]["is_default"])


class StatusAndChannels(Base):
    def make(self):
        self.absent((self.math, self.e1))
        key = self.nb.preview("결석", DAY)[0]["key"]
        self.nb.generate("결석", [key], DAY)
        return self.nb.list()["notifications"][0]["id"]

    def test_status_flow(self):
        nid = self.make()
        self.nb.update_body(nid, "수정한 문구")
        self.nb.set_status(nid, "실패", "연락 안 됨")
        row = self.nb.list()["notifications"][0]
        self.assertEqual((row["status"], row["error"], row["body"]), ("실패", "연락 안 됨", "수정한 문구"))
        self.nb.set_status(nid, "발송완료")
        row = self.nb.list()["notifications"][0]
        self.assertTrue(row["sent_at"] and row["error"] == "")
        with self.assertRaises(ValidationError):
            self.nb.update_body(nid, "x")
        with self.assertRaises(ValidationError):
            self.nb.delete(nid)
        with self.assertRaises(ValidationError):
            self.nb.set_status(nid, "기타")
        self.nb.set_status(nid, "대기")
        self.nb.delete(nid)

    def test_pluggable_channel(self):
        sent = []

        class Ok(Channel):
            name, auto_send = "테스트", True

            def send(self, notification):
                sent.append(notification["recipients"][0]["phone"])

        class Bad(Channel):
            name, auto_send = "불량", True

            def send(self, notification):
                raise ChannelError("회선 오류")

        CHANNELS.update({"테스트": Ok(), "불량": Bad()})
        try:
            nid = self.make()
            with self.assertRaises(ValidationError):
                self.nb.dispatch(nid)                                   # 수동 채널은 자동 발송 불가
            self.conn.execute("UPDATE notification SET channel = '테스트' WHERE id = ?", (nid,))
            self.nb.dispatch(nid)
            self.assertEqual(sent, ["010-1111-2222"])
            self.assertEqual(self.nb.list()["notifications"][0]["status"], "발송완료")
            self.conn.execute("UPDATE notification SET channel = '불량', status = '대기' WHERE id = ?", (nid,))
            self.nb.dispatch(nid)
            row = self.nb.list()["notifications"][0]
            self.assertEqual((row["status"], row["error"]), ("실패", "회선 오류"))
        finally:
            CHANNELS.pop("테스트", None)
            CHANNELS.pop("불량", None)


class BackupRules(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.backup_dir = root / "backup"
        self.extra = root / "cloud"
        self.extra.mkdir()
        self.env = mock.patch.dict(os.environ, {"ACADEMY_BACKUP_DIR": str(self.backup_dir)})
        self.env.start()
        self.conn = connect(str(root / "academy.db"))
        auth = AuthService(self.conn)
        self.boss = auth.create_first_director("원장", "1234")
        self.teacher = auth.create_user(self.boss, "김강사", "강사", "1111")
        Registry(self.conn, self.boss).create_family("백업가족")

    def tearDown(self):
        self.conn.close()
        self.env.stop()
        self.tmp.cleanup()

    def test_backup_content_and_change_tracking(self):
        self.assertTrue(backup.has_changes(self.conn))
        result = backup.BackupService(self.conn, self.boss).run()
        copy = sqlite3.connect(str(self.backup_dir / result["name"]))
        self.assertEqual(copy.execute("SELECT name FROM family").fetchone()[0], "백업가족")
        copy.close()
        self.assertFalse(backup.has_changes(self.conn))
        self.assertIsNone(backup.run_if_changed(self.conn, "종료"))
        Registry(self.conn, self.boss).create_family("새 가족")
        self.assertTrue(backup.has_changes(self.conn))
        self.assertIsNone(backup.run_if_changed(self.conn, "시작", min_age_hours=24))   # 방금 백업함
        self.assertIsNotNone(backup.run_if_changed(self.conn, "종료"))
        self.assertEqual(len(backup.list_backups()), 2)

    def test_retention_and_extra_dir(self):
        settings.set_int(self.conn, self.boss, "backup_keep", "2")
        settings.set_text(self.conn, self.boss, "backup_extra_dir", str(self.extra))
        for _ in range(4):
            backup.run_backup(self.conn, self.boss.id)
        self.assertEqual(len(backup.list_backups()), 2)
        self.assertEqual(len(backup.list_backups(self.extra)), 2)
        with self.assertRaises(ValidationError):
            settings.set_text(self.conn, self.boss, "backup_extra_dir", str(self.extra / "없는폴더"))

    def test_extra_dir_failure_is_not_fatal(self):
        settings.set_text(self.conn, self.boss, "backup_extra_dir", str(self.extra))
        self.extra.rmdir()                                           # 폴더가 사라진 상황(외장 디스크 분리 등)
        result = backup.run_backup(self.conn, self.boss.id)
        self.assertTrue(result["errors"])
        self.assertTrue((self.backup_dir / result["name"]).exists())

    def test_director_only(self):
        with self.assertRaises(PermissionDenied):
            backup.BackupService(self.conn, self.teacher).run()
        with self.assertRaises(PermissionDenied):
            backup.BackupService(self.conn, self.teacher).overview()


class HistoryAndSettings(Base):
    def test_history_listing(self):
        h = HistoryService(self.conn, self.boss)
        everything = h.list()
        first = everything["rows"][0]
        self.assertTrue(first["action"] and first["at"])
        by_cat = h.list(category="가족")["rows"]
        self.assertTrue(by_cat and all(r["action"] in ("가족 등록", "보호자 등록", "가족 메모 수정", "가족 이름 변경", "가족 삭제", "보호자 수정", "보호자 삭제") for r in by_cat))
        targets = [r["target"] for r in h.list(category="학생")["rows"]]
        self.assertIn("학생 김민수", targets)
        page = h.list(limit=5)
        self.assertTrue(page["has_more"])
        older = h.list(limit=5, before_id=page["rows"][-1]["id"])["rows"]
        self.assertTrue(older and older[0]["id"] < page["rows"][-1]["id"])
        with self.assertRaises(PermissionDenied):
            HistoryService(self.conn, self.t1).list()
        with self.assertRaises(ValidationError):
            h.list(category="없는분류")

    def test_private_values_not_in_history(self):
        self.reg.save_private(self.s1, "010-9999-8888", "비밀주소", "학교")
        self.reg.update_memo(self.fam, "민감한 메모 내용")
        dump = str(HistoryService(self.conn, self.boss).list(limit=500)["rows"])
        for secret in ("010-9999-8888", "비밀주소", "민감한 메모 내용"):
            self.assertNotIn(secret, dump)

    def test_settings_atomic(self):
        with self.assertRaises(ValidationError):
            settings.set_many(self.conn, self.boss, {"academy_name": "새이름", "backup_keep": "0"})
        self.assertEqual(settings.get_text(self.conn, "academy_name"), "한빛학원")
        with self.assertRaises(ValidationError):
            settings.set_text(self.conn, self.boss, "academy_name", "  ")
        with self.assertRaises(PermissionDenied):
            settings.set_many(self.conn, self.t1, {"academy_name": "x"})
        out = settings.set_many(self.conn, self.boss, {"academy_name": "새이름", "backup_keep": "10"})
        self.assertEqual((out["academy_name"], out["backup_keep"]), ("새이름", 10))


if __name__ == "__main__":
    unittest.main()
