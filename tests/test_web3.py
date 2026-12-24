"""3단계 API 점검: 알림 권한, 백업·이력·문구 틀이 강사에게 새지 않는지, 복원 스크립트."""
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import quote

from app.db.database import connect
from app.web.server import AppServer
from tests.test_web import Client

DAY = "2026-04-06"


class Web3Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        os.environ["ACADEMY_BACKUP_DIR"] = str(Path(cls.tmp.name) / "backup")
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
        os.environ.pop("ACADEMY_BACKUP_DIR", None)
        cls.tmp.cleanup()

    def test_stage3_api(self):
        boss = Client(self.port)
        boss.call("POST", "/api/setup", {"name": "원장", "pin": "1234", "pin2": "1234"})
        for name, pin in (("김강사", "1111"), ("이강사", "2222")):
            boss.call("POST", "/api/users", {"name": name, "role": "강사", "pin": pin, "pin2": pin})
        users = {u["name"]: u["id"] for u in boss.call("GET", "/api/users")[1]["users"]}
        math = boss.call("POST", "/api/classes", {"name": "수학", "type": "정규", "fee": "150000"})[1]["id"]
        boss.call("PUT", f"/api/classes/{math}/teachers", {"user_ids": [users["김강사"]]})
        fam = boss.call("POST", "/api/families", {"name": "김가족"})[1]["id"]
        boss.call("POST", f"/api/families/{fam}/guardians", {"name": "김어머니", "relation": "어머니", "phone": "010-1111-2222"})
        sid = boss.call("POST", "/api/students", {"name": "김민수", "grade": "중1", "family_id": fam})[1]["id"]
        eid = boss.call("POST", f"/api/students/{sid}/enrollments", {"class_id": math, "start_date": "2026-03-02"})[1]["id"]
        kim, lee = Client(self.port), Client(self.port)
        kim.call("POST", "/api/login", {"user_id": users["김강사"], "pin": "1111"})
        lee.call("POST", "/api/login", {"user_id": users["이강사"], "pin": "2222"})
        kim.call("PUT", f"/api/classes/{math}/attendance", {"date": DAY, "entries": [{"enrollment_id": eid, "status": "결석"}]})

        # 설정: 텍스트 설정 포함, 강사 차단
        self.assertEqual(boss.call("PUT", "/api/settings", {"academy_name": "한빛학원", "backup_keep": 5})[1]["academy_name"], "한빛학원")
        self.assertEqual(boss.call("PUT", "/api/settings", {"academy_name": "", "backup_keep": 5})[0], 400)
        self.assertEqual(kim.call("PUT", "/api/settings", {"academy_name": "x"})[0], 403)

        # 알림: 미리보기 → 생성(중복 방지) → 이력
        q = f"/api/notifications/preview?type={quote('결석')}&date={DAY}"
        items = kim.call("GET", q)[1]["items"]
        self.assertEqual([i["title"] for i in items], ["김가족"])
        self.assertIn("한빛학원", items[0]["message"])
        self.assertIn("김어머니님", items[0]["message"])
        self.assertEqual(lee.call("GET", q)[1]["items"], [])                      # 비담당 강사에게는 대상 없음
        self.assertEqual(lee.call("GET", q + f"&class_id={math}")[0], 403)
        gen = {"type": "결석", "keys": [items[0]["key"]], "date": DAY}
        self.assertEqual(kim.call("POST", "/api/notifications/generate", gen)[1], {"created": 1, "skipped": 0})
        self.assertEqual(kim.call("POST", "/api/notifications/generate", gen)[1], {"created": 0, "skipped": 1})
        self.assertEqual(kim.call("GET", f"/api/notifications/preview?type={quote('미납')}")[0], 403)
        mine = kim.call("GET", "/api/notifications")[1]
        self.assertEqual((mine["counts"]["대기"], len(mine["notifications"])), (1, 1))
        nid = mine["notifications"][0]["id"]
        self.assertEqual(lee.call("GET", "/api/notifications")[1]["notifications"], [])
        self.assertEqual(lee.call("PUT", f"/api/notifications/{nid}/status", {"status": "발송완료"})[0], 403)
        self.assertEqual(kim.call("PUT", f"/api/notifications/{nid}/body", {"body": "수정한 안내 문구"})[0], 200)
        self.assertEqual(kim.call("PUT", f"/api/notifications/{nid}/status", {"status": "발송완료"})[0], 200)
        self.assertEqual(kim.call("DELETE", f"/api/notifications/{nid}")[0], 400)   # 발송 완료는 삭제 불가
        self.assertEqual(boss.call("GET", "/api/notifications?status=" + quote("발송완료"))[1]["notifications"][0]["body"], "수정한 안내 문구")

        # 문구 틀·백업·이력: 원장 전용
        for client in (kim, lee):
            self.assertEqual(client.call("GET", "/api/notification-templates")[0], 403)
            self.assertEqual(client.call("GET", "/api/backups")[0], 403)
            self.assertEqual(client.call("POST", "/api/backups/run", {})[0], 403)
            self.assertEqual(client.call("GET", "/api/history")[0], 403)
        tpl = boss.call("PUT", "/api/notification-templates", {"type": "결석", "body": "{학원명} {날짜} {내역}"})
        self.assertEqual(tpl[0], 200)
        self.assertFalse(tpl[1]["templates"]["결석"]["is_default"])
        self.assertEqual(boss.call("PUT", "/api/notification-templates", {"type": "결석", "body": "{없는항목}"})[0], 400)
        self.assertTrue(boss.call("PUT", "/api/notification-templates", {"type": "결석", "body": ""})[1]["templates"]["결석"]["is_default"])

        run = boss.call("POST", "/api/backups/run", {})[1]
        self.assertTrue(run["name"].startswith("academy_") and run["backups"])
        self.assertEqual(boss.call("GET", "/api/backups")[1]["backups"][0]["name"], run["name"])
        hist = boss.call("GET", "/api/history?category=" + quote("알림"))[1]
        self.assertTrue(hist["rows"] and all("알림" in r["action"] or "문구" in r["action"] for r in hist["rows"]))
        self.assertIn("categories", hist)


class RestoreScript(unittest.TestCase):
    def test_restore_roundtrip(self):
        root = Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            db, bdir = tmp / "academy.db", tmp / "backup"
            env = {**os.environ, "ACADEMY_DB": str(db), "ACADEMY_BACKUP_DIR": str(bdir)}
            code = ("from app.db.database import connect; from app.services.registry import Registry; "
                    "from app.services.auth import AuthService; from app.services import backup; "
                    "c = connect(); u = AuthService(c).create_first_director('원장', '1234'); "
                    "Registry(c, u).create_family('복원가족'); print(backup.run_backup(c, u.id)['name']); "
                    "Registry(c, u).create_family('나중에 만든 가족'); c.close()")
            name = subprocess.run([sys.executable, "-c", code], cwd=root, env=env, capture_output=True, text=True, check=True).stdout.strip()
            result = subprocess.run([sys.executable, "restore.py", name], cwd=root, env=env, input="예\n", capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("복원했습니다", result.stdout)
            self.assertTrue(list(tmp.glob("academy_before_restore_*.db")))
            import sqlite3
            conn = sqlite3.connect(str(db))
            self.assertEqual([r[0] for r in conn.execute("SELECT name FROM family")], ["복원가족"])
            conn.close()
            cancel = subprocess.run([sys.executable, "restore.py", name], cwd=root, env=env, input="아니오\n", capture_output=True, text=True)
            self.assertIn("취소", cancel.stdout)


if __name__ == "__main__":
    unittest.main()
