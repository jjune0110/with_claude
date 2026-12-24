"""2단계 API 점검: 출결·성적 권한, 수납이 강사에게 새지 않는지."""
import threading
import unittest
from urllib.parse import quote

from app.db.database import connect
from app.web.server import AppServer
from tests.test_web import Client


class Web2Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ready = threading.Event()
        holder = {}

        def run():
            server = AppServer(("127.0.0.1", 0), connect(":memory:"))
            holder["server"] = server
            ready.set()
            server.serve_forever()
            server.server_close()

        cls.thread = threading.Thread(target=run, daemon=True)
        cls.thread.start()
        ready.wait(10)
        cls.server = holder["server"]
        cls.port = cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.thread.join(5)

    def test_stage2_api(self):
        boss = Client(self.port)
        boss.call("POST", "/api/setup", {"name": "원장", "pin": "1234", "pin2": "1234"})
        for name, pin in (("김강사", "1111"), ("이강사", "2222")):
            boss.call("POST", "/api/users", {"name": name, "role": "강사", "pin": pin, "pin2": pin})
        users = {u["name"]: u["id"] for u in boss.call("GET", "/api/users")[1]["users"]}
        math = boss.call("POST", "/api/classes", {"name": "수학", "type": "정규", "fee": "150000"})[1]["id"]
        boss.call("PUT", f"/api/classes/{math}/teachers", {"user_ids": [users["김강사"]]})
        special = boss.call("POST", "/api/classes", {"name": "방학 특강", "type": "특강", "start_date": "2026-07-20",
                                                      "end_date": "2026-08-20", "fee": "300000"})[1]["id"]
        fam = boss.call("POST", "/api/families", {"name": "김가족"})[1]["id"]
        sid = boss.call("POST", "/api/students", {"name": "김민수", "grade": "중1", "family_id": fam})[1]["id"]
        eid = boss.call("POST", f"/api/students/{sid}/enrollments", {"class_id": math, "start_date": "2026-03-02"})[1]["id"]
        boss.call("POST", f"/api/students/{sid}/enrollments", {"class_id": special, "start_date": "2026-07-20"})

        kim, lee = Client(self.port), Client(self.port)
        kim.call("POST", "/api/login", {"user_id": users["김강사"], "pin": "1111"})
        lee.call("POST", "/api/login", {"user_id": users["이강사"], "pin": "2222"})

        # 수업 목록(금액 없음) / editable 플래그
        classes = {c["id"]: c for c in kim.call("GET", "/api/class-options")[1]["classes"]}
        self.assertTrue(classes[math]["editable"])
        self.assertFalse(classes[special]["editable"])
        self.assertNotIn("fee", classes[math])
        self.assertFalse({c["id"]: c for c in lee.call("GET", "/api/class-options")[1]["classes"]}[math]["editable"])

        # 출결: 담당 강사만 입력, 다른 강사는 조회만
        status, sheet = kim.call("GET", f"/api/classes/{math}/attendance?date=2026-04-06")
        self.assertEqual((status, sheet["editable"], len(sheet["rows"])), (200, True, 1))
        self.assertEqual(kim.call("PUT", f"/api/classes/{math}/attendance",
                                  {"date": "2026-04-06", "entries": [{"enrollment_id": eid, "status": "결석"}]})[0], 200)
        self.assertEqual(lee.call("PUT", f"/api/classes/{math}/attendance",
                                  {"date": "2026-04-06", "entries": [{"enrollment_id": eid, "status": "출석"}]})[0], 403)
        self.assertFalse(lee.call("GET", f"/api/classes/{math}/attendance?date=2026-04-06")[1]["editable"])
        self.assertEqual(kim.call("PUT", f"/api/classes/{math}/attendance",
                                  {"date": "2026-04-06", "entries": [{"enrollment_id": eid, "status": "보강완료"}]})[0], 400)
        self.assertEqual(kim.call("GET", f"/api/classes/{math}/attendance?date=bad")[0], 400)

        # 성적·진도
        self.assertEqual(kim.call("POST", f"/api/classes/{math}/scores",
                                  {"date": "2026-04-20", "title": "단원평가", "max_score": "100", "scores": {str(eid): "88"}})[0], 200)
        self.assertEqual(lee.call("POST", f"/api/classes/{math}/scores",
                                  {"date": "2026-04-20", "title": "x", "max_score": "100", "scores": {str(eid): "50"}})[0], 403)
        self.assertEqual(kim.call("POST", f"/api/classes/{math}/progress", {"date": "2026-04-20", "note": "p.45~60"})[1]["count"], 1)
        records = lee.call("GET", f"/api/classes/{math}/grades")[1]
        self.assertEqual(len(records["records"]), 2)
        self.assertFalse(records["editable"])
        rid = records["records"][0]["id"]
        self.assertEqual(lee.call("DELETE", f"/api/grade-records/{rid}")[0], 403)
        self.assertEqual(kim.call("DELETE", f"/api/grade-records/{rid}")[0], 200)

        # 학생 상세: 출결·성적은 전원, 미납은 원장만
        d_kim = kim.call("GET", f"/api/students/{sid}")[1]
        self.assertEqual(d_kim["attendance"]["recent"][0]["status"], "결석")
        self.assertEqual(len(d_kim["records"]), 1)
        self.assertIsNone(d_kim["unpaid"])
        self.assertEqual(boss.call("GET", f"/api/students/{sid}")[1]["unpaid"], {"count": 1, "total": 300000})  # 특강 자동 청구

        # 수납: 강사 전부 차단
        for method, path, body in (("GET", "/api/invoices", None), ("GET", "/api/billing/preview?month=2026-04", None),
                                   ("GET", "/api/billing/unpaid", None), ("POST", "/api/billing/generate", {"month": "2026-04", "enrollment_ids": [eid]}),
                                   ("PUT", "/api/invoices/1/pay", {"paid_date": "2026-04-01"}), ("PUT", "/api/invoices/1/adjust", {"adjust_amount": "-1", "reason": "x"}),
                                   ("DELETE", "/api/invoices/1", None)):
            self.assertEqual(kim.call(method, path, body)[0], 403, path)

        # 수납: 원장 흐름
        self.assertEqual(boss.call("GET", "/api/billing/preview?month=2026-4")[0], 400)
        rows = boss.call("GET", "/api/billing/preview?month=2026-04")[1]["rows"]
        self.assertEqual([r["student_name"] for r in rows], ["김민수"])
        self.assertEqual(boss.call("POST", "/api/billing/generate", {"month": "2026-04", "enrollment_ids": [eid]})[1], {"created": 1, "skipped": 0})
        listing = boss.call("GET", "/api/invoices?month=2026-04")[1]
        self.assertEqual(listing["totals"]["unpaid"], 150000)
        inv = listing["invoices"][0]["id"]
        self.assertEqual(boss.call("PUT", f"/api/invoices/{inv}/adjust", {"adjust_amount": "-10000", "reason": ""})[0], 400)
        self.assertEqual(boss.call("PUT", f"/api/invoices/{inv}/adjust", {"adjust_amount": "-10000", "reason": "형제 감면"})[0], 200)
        self.assertEqual(boss.call("PUT", f"/api/invoices/{inv}/pay", {"paid_date": "2026-04-10"})[0], 200)
        totals = boss.call("GET", "/api/invoices?month=2026-04")[1]["totals"]
        self.assertEqual((totals["paid"], totals["unpaid"]), (140000, 0))
        summary = boss.call("GET", "/api/billing/unpaid")[1]
        self.assertEqual((summary["count"], summary["total"], summary["groups"][0]["label"]), (1, 300000, "김가족"))
        self.assertEqual(boss.call("GET", "/api/invoices?status=" + quote("기타"))[0], 400)


if __name__ == "__main__":
    unittest.main()
