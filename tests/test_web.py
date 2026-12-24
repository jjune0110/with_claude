"""웹 계층 점검: 접속 제한, 세션, CSRF 방어, 권한이 API 로 새지 않는지 확인."""
import http.client
import json
import threading
import unittest

from app.db.database import connect
from app.web.server import AppServer


class Client:
    def __init__(self, port):
        self.port = port
        self.cookie = None

    def call(self, method, path, body=None, headers=None, raw=False, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = {"X-Requested-With": "academy"} if method != "GET" else {}
        if self.cookie:
            hdrs["Cookie"] = self.cookie
        if host:
            hdrs["Host"] = host
        hdrs.update(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=hdrs)
        res = conn.getresponse()
        payload = res.read()
        for name, value in res.getheaders():
            if name.lower() == "set-cookie":
                pair = value.split(";")[0]
                self.cookie = None if pair.endswith("=") else pair
        conn.close()
        if raw:
            return res.status, payload, dict(res.getheaders())
        return res.status, (json.loads(payload) if payload else {})


class WebTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ready = threading.Event()
        cls.holder = {}

        def run():
            conn = connect(":memory:")
            server = AppServer(("127.0.0.1", 0), conn)
            cls.holder["server"] = server
            ready.set()
            server.serve_forever()
            server.server_close()

        cls.thread = threading.Thread(target=run, daemon=True)
        cls.thread.start()
        ready.wait(10)
        cls.server = cls.holder["server"]
        cls.port = cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.thread.join(5)

    # 테스트 간 상태 공유(순서 의존)를 피하려고 한 시나리오 안에서 순서대로 점검한다
    def test_full_scenario(self):
        boss = Client(self.port)

        # 정적 파일과 보안 헤더
        status, body, headers = boss.call("GET", "/", raw=True)
        self.assertEqual(status, 200)
        self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(boss.call("GET", "/static/app.js", raw=True)[0], 200)
        self.assertEqual(boss.call("GET", "/static/../app/main.py", raw=True)[0], 404)

        # 접속 제한: 잘못된 Host, 헤더 없는 변경 요청, 외부 Origin
        self.assertEqual(boss.call("GET", "/api/state", host="evil.example.com")[0], 403)
        self.assertEqual(boss.call("POST", "/api/setup", {"name": "a", "pin": "1234", "pin2": "1234"},
                                   headers={"X-Requested-With": ""})[0], 403)
        self.assertEqual(boss.call("POST", "/api/setup", {"name": "a", "pin": "1234", "pin2": "1234"},
                                   headers={"Origin": "http://evil.example.com"})[0], 403)

        # 최초 설정 → 로그인 상태
        self.assertFalse(boss.call("GET", "/api/state")[1]["has_users"])
        self.assertEqual(boss.call("POST", "/api/setup", {"name": "원장", "pin": "1234", "pin2": "9999"})[0], 400)
        status, data = boss.call("POST", "/api/setup", {"name": "원장", "pin": "1234", "pin2": "1234"})
        self.assertEqual(status, 200)
        self.assertTrue(data["user"]["is_director"])
        self.assertIsNotNone(boss.cookie)
        self.assertEqual(boss.call("POST", "/api/setup", {"name": "x", "pin": "1234", "pin2": "1234"})[0], 403)

        # 데이터 준비 (원장)
        for name, pin in (("김강사", "1111"), ("이강사", "2222")):
            self.assertEqual(boss.call("POST", "/api/users", {"name": name, "role": "강사", "pin": pin, "pin2": pin})[0], 200)
        users = {u["name"]: u["id"] for u in boss.call("GET", "/api/users")[1]["users"]}
        class_id = boss.call("POST", "/api/classes", {"name": "수학", "type": "정규", "fee": "150000"})[1]["id"]
        self.assertEqual(boss.call("PUT", f"/api/classes/{class_id}/teachers", {"user_ids": [users["김강사"]]})[0], 200)
        family_id = boss.call("POST", "/api/families", {"name": "김가족"})[1]["id"]
        student_id = boss.call("POST", "/api/students", {"name": "김민수", "grade": "중1", "family_id": family_id})[1]["id"]
        self.assertEqual(boss.call("PUT", f"/api/students/{student_id}/private",
                                   {"phone": "010-1234-5678", "address": "서울", "school": "가나중"})[0], 200)
        self.assertEqual(boss.call("POST", f"/api/students/{student_id}/enrollments",
                                   {"class_id": class_id, "start_date": "2026-03-02"})[0], 200)
        detail = boss.call("GET", f"/api/students/{student_id}")[1]
        self.assertEqual(detail["private"]["phone"], "010-1234-5678")
        self.assertEqual(detail["family_name"], "김가족")

        # 담당 강사: 개인정보·가족 열람 가능, 관리 기능 불가
        kim = Client(self.port)
        self.assertEqual(kim.call("POST", "/api/login", {"user_id": users["김강사"], "pin": "0000"})[0], 401)
        status, data = kim.call("POST", "/api/login", {"user_id": users["김강사"], "pin": "1111"})
        self.assertEqual(status, 200)
        self.assertFalse(data["user"]["is_director"])
        detail = kim.call("GET", f"/api/students/{student_id}")[1]
        self.assertEqual(detail["private"]["phone"], "010-1234-5678")
        self.assertIsNone(detail["family_name"])
        self.assertEqual(len(kim.call("GET", "/api/families")[1]["families"]), 1)
        self.assertEqual(kim.call("PUT", f"/api/families/{family_id}/memo", {"memo": "평일 저녁 선호"})[0], 200)
        self.assertEqual(kim.call("GET", "/api/classes")[0], 403)
        self.assertEqual(kim.call("GET", "/api/users")[0], 403)
        self.assertEqual(kim.call("GET", "/api/settings")[0], 403)
        self.assertEqual(kim.call("POST", "/api/students", {"name": "신입"})[0], 403)
        self.assertEqual(kim.call("POST", "/api/shutdown")[0], 403)

        # 비담당 강사: 개인정보·가족 차단, 수업정보는 열람
        lee = Client(self.port)
        lee.call("POST", "/api/login", {"user_id": users["이강사"], "pin": "2222"})
        detail = lee.call("GET", f"/api/students/{student_id}")[1]
        self.assertIsNone(detail["private"])
        self.assertIn("권한", detail["private_error"])
        self.assertEqual(detail["student"]["name"], "김민수")
        self.assertEqual(lee.call("GET", "/api/families")[1]["families"], [])
        self.assertEqual(lee.call("GET", f"/api/families/{family_id}")[0], 403)

        # 세션: 미로그인 401, 잠금 후 401, 무입력 만료
        anon = Client(self.port)
        status, data = anon.call("GET", "/api/students")
        self.assertEqual((status, data["code"]), (401, "login"))
        self.assertEqual(kim.call("POST", "/api/lock")[0], 200)
        self.assertEqual(kim.call("GET", "/api/students")[0], 401)
        token = lee.cookie.split("=", 1)[1]
        self.server.sessions[token].last -= 10_000
        self.assertEqual(lee.call("GET", "/api/students")[0], 401)

        # 설정: 일괄 검증 후 저장, 범위 밖 값은 아무것도 저장하지 않음
        self.assertEqual(boss.call("PUT", "/api/settings", {"grace_leave_months": 6, "auto_lock_minutes": 0})[0], 400)
        self.assertEqual(boss.call("GET", "/api/settings")[1]["grace_leave_months"], 3)
        self.assertEqual(boss.call("PUT", "/api/settings", {"grace_leave_months": 6})[1]["grace_leave_months"], 6)

        # 잘못된 요청 처리
        self.assertEqual(boss.call("GET", "/api/nothing")[0], 404)
        status, _, _ = boss.call("POST", "/api/families", None, raw=True)
        self.assertEqual(status, 400)  # name 누락


if __name__ == "__main__":
    unittest.main()
