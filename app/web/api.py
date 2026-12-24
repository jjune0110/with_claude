"""JSON API. 권한 판정·검증은 모두 services 계층에서 처리하고, 여기서는 요청/응답만 변환한다."""
from __future__ import annotations

import re

from ..services import settings
from ..services.attendance import AttendanceService
from ..services.backup import BackupService
from ..services.billing import BillingService
from ..services.common import PermissionDenied, ValidationError
from ..services.grades import GradeService
from ..services.history import HistoryService
from ..services.notifications import NotificationService
from ..services.registry import Registry

ROUTES = []


def route(method: str, pattern: str, access: str = "login"):
    """access: 'public' | 'login' | 'director'"""
    regex = re.compile("^" + pattern + "$")

    def decorator(func):
        ROUTES.append((method, regex, access, func))
        return func

    return decorator


def match(method: str, path: str):
    for m, regex, access, func in ROUTES:
        found = regex.match(path)
        if found and m == method:
            return func, access, [int(g) for g in found.groups()]
    return None


class Context:
    def __init__(self, server, session, params, body, query):
        self.server = server
        self.conn = server.conn
        self.auth = server.auth
        self.session = session
        self.user = session.user if session else None
        self.params = params
        self.body = body
        self.query = query
        self.reg = Registry(self.conn, self.user) if self.user else None
        self.att = AttendanceService(self.conn, self.user) if self.user else None
        self.grades = GradeService(self.conn, self.user) if self.user else None
        self.billing = BillingService(self.conn, self.user) if self.user else None
        self.notify = NotificationService(self.conn, self.user) if self.user else None
        self.backup = BackupService(self.conn, self.user) if self.user else None
        self.history = HistoryService(self.conn, self.user) if self.user else None
        self.new_user = None      # 로그인 성공 시 세션 발급
        self.end_session = False  # 로그아웃·잠금 시 세션 폐기

    def s(self, key: str) -> str:
        value = self.body.get(key, "")
        return "" if value is None else str(value)

    def q_int(self, key: str):
        """쿼리스트링 정수 (없으면 None)."""
        value = self.query.get(key)
        if value in (None, ""):
            return None
        try:
            return int(value)
        except ValueError:
            raise ValidationError("잘못된 요청입니다.") from None

    def opt_int(self, key: str):
        value = self.body.get(key)
        if value in (None, ""):
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            raise ValidationError("잘못된 요청입니다.") from None


def user_dict(user) -> dict:
    return {"id": user.id, "name": user.name, "role": user.role, "is_director": user.is_director}


# ---------------------------------------------------------------- 세션
@route("GET", r"/api/state", "public")
def state(c):
    return {
        "has_users": c.auth.has_users(),
        "user": user_dict(c.user) if c.user else None,
        "lock_minutes": settings.get_int(c.conn, "auto_lock_minutes"),
    }


@route("GET", r"/api/login-users", "public")
def login_users(c):
    return {"users": c.auth.list_login_users()}


@route("POST", r"/api/setup", "public")
def setup(c):
    if c.s("pin") != c.s("pin2"):
        raise ValidationError("PIN 확인이 일치하지 않습니다.")
    user = c.auth.create_first_director(c.s("name"), c.s("pin"))
    c.new_user = user
    return {"user": user_dict(user)}


@route("POST", r"/api/login", "public")
def login(c):
    user_id = c.opt_int("user_id")
    if user_id is None:
        raise ValidationError("사용자를 선택하십시오.")
    user = c.auth.login(user_id, c.s("pin"))
    c.new_user = user
    return {"user": user_dict(user)}


@route("POST", r"/api/logout", "public")
def logout(c):
    c.end_session = True
    return {"ok": True}


@route("POST", r"/api/lock", "public")
def lock(c):
    c.end_session = True
    return {"ok": True}


@route("POST", r"/api/ping")
def ping(c):
    return {"ok": True}


@route("POST", r"/api/shutdown", "director")
def shutdown(c):
    c.server.request_shutdown()
    return {"ok": True}


# ---------------------------------------------------------------- 학생
@route("GET", r"/api/students")
def students(c):
    return {"students": c.reg.list_students(c.query.get("q", ""))}


@route("POST", r"/api/students")
def student_create(c):
    return {"id": c.reg.create_student(c.s("name"), c.s("grade"), c.opt_int("family_id"))}


@route("GET", r"/api/students/(\d+)")
def student_detail(c):
    sid = c.params[0]
    student = c.reg.get_student(sid)
    out = {"student": student, "enrollments": c.reg.list_enrollments(sid),
           "private": None, "private_error": None, "family_name": None}
    try:
        out["private"] = c.reg.get_private(sid)
    except PermissionDenied as exc:
        out["private_error"] = str(exc)
    if c.user.is_director and student["family_id"]:
        out["family_name"] = next(
            (f["name"] for f in c.reg.list_families() if f["id"] == student["family_id"]), None)
    out["attendance"] = c.att.student_history(sid)                       # 수업정보: 전원 열람
    out["records"] = c.grades.student_records(sid)
    out["unpaid"] = c.billing.student_unpaid(sid) if c.user.is_director else None
    return out


@route("PUT", r"/api/students/(\d+)")
def student_update(c):
    c.reg.update_student(c.params[0], c.s("name"), c.s("grade"), c.opt_int("family_id"))
    return {"ok": True}


@route("DELETE", r"/api/students/(\d+)")
def student_delete(c):
    c.reg.delete_student(c.params[0])
    return {"ok": True}


@route("PUT", r"/api/students/(\d+)/private")
def student_private(c):
    c.reg.save_private(c.params[0], c.s("phone"), c.s("address"), c.s("school"))
    return {"ok": True}


# ---------------------------------------------------------------- 수강
@route("POST", r"/api/students/(\d+)/enrollments")
def enroll(c):
    class_id = c.opt_int("class_id")
    if class_id is None:
        raise ValidationError("수업을 선택하십시오.")
    return {"id": c.reg.enroll(c.params[0], class_id, c.s("start_date"))}


@route("PUT", r"/api/enrollments/(\d+)")
def enrollment_status(c):
    c.reg.set_status(c.params[0], c.s("status"), c.s("date"))
    return {"ok": True}


@route("DELETE", r"/api/enrollments/(\d+)")
def enrollment_delete(c):
    c.reg.remove_enrollment(c.params[0])
    return {"ok": True}


# ---------------------------------------------------------------- 가족·보호자
@route("GET", r"/api/families")
def families(c):
    return {"families": c.reg.list_families()}


@route("POST", r"/api/families")
def family_create(c):
    return {"id": c.reg.create_family(c.s("name"))}


@route("GET", r"/api/families/(\d+)")
def family_detail(c):
    fid = c.params[0]
    return {"family": c.reg.get_family(fid), "students": c.reg.family_students(fid),
            "guardians": c.reg.list_guardians(fid)}


@route("PUT", r"/api/families/(\d+)")
def family_rename(c):
    c.reg.rename_family(c.params[0], c.s("name"))
    return {"ok": True}


@route("DELETE", r"/api/families/(\d+)")
def family_delete(c):
    c.reg.delete_family(c.params[0])
    return {"ok": True}


@route("PUT", r"/api/families/(\d+)/memo")
def family_memo(c):
    c.reg.update_memo(c.params[0], c.s("memo"))
    return {"ok": True}


@route("POST", r"/api/families/(\d+)/guardians")
def guardian_add(c):
    return {"id": c.reg.add_guardian(c.params[0], c.s("name"), c.s("relation"), c.s("phone"),
                                     bool(c.body.get("contact_restricted")))}


@route("PUT", r"/api/guardians/(\d+)")
def guardian_update(c):
    c.reg.update_guardian(c.params[0], c.s("name"), c.s("relation"), c.s("phone"),
                          bool(c.body.get("contact_restricted")))
    return {"ok": True}


@route("DELETE", r"/api/guardians/(\d+)")
def guardian_delete(c):
    c.reg.delete_guardian(c.params[0])
    return {"ok": True}


# ---------------------------------------------------------------- 수업·특강 (원장)
@route("GET", r"/api/classes", "director")
def classes(c):
    return {"classes": c.reg.list_classes()}


@route("POST", r"/api/classes", "director")
def class_create(c):
    return {"id": c.reg.create_class(c.s("name"), c.s("type"), c.s("start_date"), c.s("end_date"), c.s("fee"))}


@route("PUT", r"/api/classes/(\d+)", "director")
def class_update(c):
    c.reg.update_class(c.params[0], c.s("name"), c.s("type"), c.s("start_date"), c.s("end_date"), c.s("fee"))
    return {"ok": True}


@route("DELETE", r"/api/classes/(\d+)", "director")
def class_delete(c):
    c.reg.delete_class(c.params[0])
    return {"ok": True}


@route("GET", r"/api/classes/(\d+)/teachers", "director")
def class_teachers(c):
    return {"candidates": c.reg.teacher_candidates(), "selected": c.reg.get_teacher_ids(c.params[0])}


@route("PUT", r"/api/classes/(\d+)/teachers", "director")
def class_set_teachers(c):
    ids = c.body.get("user_ids")
    if not isinstance(ids, list):
        raise ValidationError("잘못된 요청입니다.")
    c.reg.set_teachers(c.params[0], ids)
    return {"ok": True}


# ---------------------------------------------------------------- 사용자·설정 (원장)
@route("GET", r"/api/users", "director")
def users(c):
    return {"users": c.auth.list_users()}


@route("POST", r"/api/users", "director")
def user_create(c):
    if c.s("pin") != c.s("pin2"):
        raise ValidationError("PIN 확인이 일치하지 않습니다.")
    return {"id": c.auth.create_user(c.user, c.s("name"), c.s("role"), c.s("pin")).id}


@route("PUT", r"/api/users/(\d+)/pin", "director")
def user_pin(c):
    if c.s("pin") != c.s("pin2"):
        raise ValidationError("PIN 확인이 일치하지 않습니다.")
    c.auth.reset_pin(c.user, c.params[0], c.s("pin"))
    return {"ok": True}


@route("PUT", r"/api/users/(\d+)/active", "director")
def user_active(c):
    c.auth.set_active(c.user, c.params[0], bool(c.body.get("active")))
    return {"ok": True}


@route("GET", r"/api/settings", "director")
def settings_get(c):
    return settings.get_all(c.conn)


@route("PUT", r"/api/settings", "director")
def settings_put(c):
    return settings.set_many(c.conn, c.user, c.body)


# ---------------------------------------------------------------- 출결 (조회: 전원 / 입력: 원장·담당 강사)
@route("GET", r"/api/class-options")
def class_options(c):
    return {"classes": c.reg.list_class_options()}


@route("GET", r"/api/classes/(\d+)/attendance")
def attendance_sheet(c):
    return c.att.sheet(c.params[0], c.query.get("date", ""))


@route("PUT", r"/api/classes/(\d+)/attendance")
def attendance_save(c):
    return c.att.save_sheet(c.params[0], c.s("date"), c.body.get("entries"))


# ---------------------------------------------------------------- 성적·진도 (조회: 전원 / 입력: 원장·담당 강사)
@route("GET", r"/api/classes/(\d+)/roster")
def class_roster(c):
    return {"rows": c.grades.roster(c.params[0], c.query.get("date", ""))}


@route("GET", r"/api/classes/(\d+)/grades")
def grade_list(c):
    return c.grades.list_records(c.params[0])


@route("POST", r"/api/classes/(\d+)/scores")
def score_add(c):
    return {"count": c.grades.add_scores(c.params[0], c.s("date"), c.s("title"), c.s("max_score"), c.body.get("scores"))}


@route("POST", r"/api/classes/(\d+)/progress")
def progress_add(c):
    return {"count": c.grades.add_progress(c.params[0], c.s("date"), c.s("note"), c.opt_int("enrollment_id"))}


@route("PUT", r"/api/grade-records/(\d+)")
def grade_update(c):
    c.grades.update_record(c.params[0], c.s("date"), c.s("title"), c.s("score"), c.s("max_score"), c.s("note"))
    return {"ok": True}


@route("DELETE", r"/api/grade-records/(\d+)")
def grade_delete(c):
    c.grades.delete_record(c.params[0])
    return {"ok": True}


# ---------------------------------------------------------------- 수납 (원장 전용)
@route("GET", r"/api/billing/preview", "director")
def billing_preview(c):
    return {"rows": c.billing.preview_month(c.query.get("month", ""))}


@route("POST", r"/api/billing/generate", "director")
def billing_generate(c):
    return c.billing.generate_month(c.s("month"), c.body.get("enrollment_ids"))


@route("GET", r"/api/billing/unpaid", "director")
def billing_unpaid(c):
    return c.billing.unpaid_summary()


@route("GET", r"/api/invoices", "director")
def invoices(c):
    return c.billing.list_invoices(c.query.get("month"), c.query.get("status"), c.query.get("q"))


@route("PUT", r"/api/invoices/(\d+)/pay", "director")
def invoice_pay(c):
    c.billing.mark_paid(c.params[0], c.s("paid_date"))
    return {"ok": True}


@route("PUT", r"/api/invoices/(\d+)/unpay", "director")
def invoice_unpay(c):
    c.billing.cancel_paid(c.params[0])
    return {"ok": True}


@route("PUT", r"/api/invoices/(\d+)/adjust", "director")
def invoice_adjust(c):
    c.billing.adjust(c.params[0], c.s("adjust_amount"), c.s("reason"))
    return {"ok": True}


@route("DELETE", r"/api/invoices/(\d+)", "director")
def invoice_delete(c):
    c.billing.delete_invoice(c.params[0])
    return {"ok": True}


# ---------------------------------------------------------------- 알림 (결석·성적: 원장·담당 강사 / 미납: 원장)
@route("GET", r"/api/notifications/preview")
def notify_preview(c):
    return {"items": c.notify.preview(c.query.get("type", ""), c.query.get("date"), c.q_int("class_id"), c.query.get("date_from"))}


@route("POST", r"/api/notifications/generate")
def notify_generate(c):
    return c.notify.generate(c.s("type"), c.body.get("keys"), c.body.get("date"), c.opt_int("class_id"), c.body.get("date_from"))


@route("GET", r"/api/notifications")
def notify_list(c):
    return c.notify.list(c.query.get("status"), c.query.get("type"), c.query.get("q"))


@route("PUT", r"/api/notifications/(\d+)/status")
def notify_status(c):
    c.notify.set_status(c.params[0], c.s("status"), c.s("error"))
    return {"ok": True}


@route("PUT", r"/api/notifications/(\d+)/body")
def notify_body(c):
    c.notify.update_body(c.params[0], c.s("body"))
    return {"ok": True}


@route("DELETE", r"/api/notifications/(\d+)")
def notify_delete(c):
    c.notify.delete(c.params[0])
    return {"ok": True}


@route("GET", r"/api/notification-templates", "director")
def template_get(c):
    return {"templates": c.notify.templates()}


@route("PUT", r"/api/notification-templates", "director")
def template_put(c):
    c.notify.save_template(c.s("type"), c.s("body"))
    return {"templates": c.notify.templates()}


# ---------------------------------------------------------------- 백업·수정 이력 (원장 전용)
@route("GET", r"/api/backups", "director")
def backups(c):
    return c.backup.overview()


@route("POST", r"/api/backups/run", "director")
def backup_run(c):
    result = c.backup.run()
    return {**result, **c.backup.overview()}


@route("GET", r"/api/history", "director")
def history(c):
    return c.history.list(c.query.get("category"), c.query.get("user"), c.q_int("limit") or 200, c.q_int("before"))
