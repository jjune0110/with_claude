"""데이터베이스 스키마.

스키마를 바꿀 때는 MIGRATIONS 끝에 새 스크립트를 추가한다.
적용 여부는 SQLite의 PRAGMA user_version 으로 관리하므로 기존 데이터는 유지된다.
(3단계: notification 등도 이 방식으로 추가)
"""

MIGRATION_1 = """
CREATE TABLE user (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    name      TEXT NOT NULL UNIQUE,
    role      TEXT NOT NULL CHECK (role IN ('원장', '강사')),
    pin_hash  TEXT NOT NULL,
    active    INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE family (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    name             TEXT NOT NULL,
    memo             TEXT NOT NULL DEFAULT '',
    memo_updated_by  INTEGER REFERENCES user(id),
    memo_updated_at  TEXT
);

CREATE TABLE guardian (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    family_id          INTEGER NOT NULL REFERENCES family(id) ON DELETE CASCADE,
    name               TEXT NOT NULL,
    relation           TEXT NOT NULL DEFAULT '',
    phone              TEXT NOT NULL DEFAULT '',
    contact_restricted INTEGER NOT NULL DEFAULT 0
);

-- 수업정보 영역: 모든 사용자가 열람
CREATE TABLE student (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    family_id  INTEGER REFERENCES family(id) ON DELETE SET NULL,
    name       TEXT NOT NULL,
    grade      TEXT NOT NULL DEFAULT ''
);

-- 개인정보 영역: 원장 + 담당 강사만 열람 (별도 테이블로 분리)
CREATE TABLE student_private (
    student_id INTEGER PRIMARY KEY REFERENCES student(id) ON DELETE CASCADE,
    phone      TEXT NOT NULL DEFAULT '',
    address    TEXT NOT NULL DEFAULT '',
    school     TEXT NOT NULL DEFAULT ''
);

CREATE TABLE class (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    type        TEXT NOT NULL CHECK (type IN ('정규', '특강')),
    start_date  TEXT,
    end_date    TEXT,
    fee         INTEGER NOT NULL DEFAULT 0 CHECK (fee >= 0),
    CHECK (type = '정규' OR (start_date IS NOT NULL AND end_date IS NOT NULL))
);

CREATE TABLE class_teacher (
    class_id INTEGER NOT NULL REFERENCES class(id) ON DELETE CASCADE,
    user_id  INTEGER NOT NULL REFERENCES user(id),
    PRIMARY KEY (class_id, user_id)
);

CREATE TABLE enrollment (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id         INTEGER NOT NULL REFERENCES student(id) ON DELETE RESTRICT,
    class_id           INTEGER NOT NULL REFERENCES class(id) ON DELETE RESTRICT,
    status             TEXT NOT NULL DEFAULT '수강중' CHECK (status IN ('수강중', '휴원', '종료')),
    status_changed_at  TEXT NOT NULL,
    start_date         TEXT NOT NULL,
    UNIQUE (student_id, class_id)
);
CREATE INDEX idx_enrollment_student ON enrollment(student_id);
CREATE INDEX idx_enrollment_class ON enrollment(class_id);

CREATE TABLE setting (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE audit_log (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    at       TEXT NOT NULL,
    user_id  INTEGER,
    action   TEXT NOT NULL,
    target   TEXT NOT NULL DEFAULT '',
    detail   TEXT NOT NULL DEFAULT ''
);
"""

MIGRATION_2 = """
-- 출결: 수강(enrollment)별·일자별 1건. '보강완료'는 보강 일자(makeup_date)를 함께 기록한다.
CREATE TABLE attendance (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    enrollment_id  INTEGER NOT NULL REFERENCES enrollment(id) ON DELETE RESTRICT,
    date           TEXT NOT NULL,
    status         TEXT NOT NULL CHECK (status IN ('출석', '결석', '지각', '보강완료')),
    makeup_date    TEXT,
    recorded_by    INTEGER REFERENCES user(id),
    recorded_at    TEXT NOT NULL,
    UNIQUE (enrollment_id, date),
    CHECK ((status = '보강완료') = (makeup_date IS NOT NULL))
);
CREATE INDEX idx_attendance_date ON attendance(date);

-- 성적·진도: kind 로 구분 (성적: 점수/만점, 진도: 메모)
CREATE TABLE grade_record (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    enrollment_id  INTEGER NOT NULL REFERENCES enrollment(id) ON DELETE RESTRICT,
    kind           TEXT NOT NULL CHECK (kind IN ('성적', '진도')),
    date           TEXT NOT NULL,
    title          TEXT NOT NULL DEFAULT '',
    score          REAL,
    max_score      REAL,
    note           TEXT NOT NULL DEFAULT '',
    recorded_by    INTEGER REFERENCES user(id),
    recorded_at    TEXT NOT NULL,
    CHECK (kind <> '성적' OR (score IS NOT NULL AND max_score IS NOT NULL
                              AND max_score > 0 AND score >= 0 AND score <= max_score)),
    CHECK (kind <> '진도' OR length(trim(note)) > 0)
);
CREATE INDEX idx_grade_enrollment ON grade_record(enrollment_id);

-- 수납: 정규=월 청구(청구월별), 특강=등록 시 1회 청구. 금액은 청구 시점 값을 복사해 보관한다.
CREATE TABLE invoice (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    enrollment_id  INTEGER NOT NULL REFERENCES enrollment(id) ON DELETE RESTRICT,
    type           TEXT NOT NULL CHECK (type IN ('월', '특강')),
    billing_month  TEXT NOT NULL,
    amount         INTEGER NOT NULL CHECK (amount >= 0),
    adjust_amount  INTEGER NOT NULL DEFAULT 0,
    adjust_reason  TEXT NOT NULL DEFAULT '',
    final_amount   INTEGER NOT NULL CHECK (final_amount >= 0),
    status         TEXT NOT NULL DEFAULT '미납' CHECK (status IN ('미납', '납부')),
    paid_date      TEXT,
    adjusted_by    INTEGER REFERENCES user(id),
    adjusted_at    TEXT,
    created_at     TEXT NOT NULL,
    UNIQUE (enrollment_id, type, billing_month)
);
CREATE INDEX idx_invoice_status ON invoice(status);
CREATE INDEX idx_invoice_month ON invoice(billing_month);
"""

MIGRATION_3 = """
-- 알림: 문구 틀과 발송 이력. 채널(수동/문자/알림톡)은 notification.channel 로 구분하며 app/notify 에서 교체한다.
CREATE TABLE notification_template (
    type        TEXT PRIMARY KEY CHECK (type IN ('결석', '미납', '성적')),
    body        TEXT NOT NULL,
    updated_by  INTEGER REFERENCES user(id),
    updated_at  TEXT
);

CREATE TABLE notification (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    family_id        INTEGER REFERENCES family(id) ON DELETE SET NULL,
    type             TEXT NOT NULL CHECK (type IN ('결석', '미납', '성적')),
    subject          TEXT NOT NULL DEFAULT '',
    recipients_json  TEXT NOT NULL DEFAULT '[]',
    body             TEXT NOT NULL,
    channel          TEXT NOT NULL DEFAULT '수동',
    status           TEXT NOT NULL DEFAULT '대기' CHECK (status IN ('대기', '발송완료', '실패')),
    error            TEXT NOT NULL DEFAULT '',
    ref_key          TEXT NOT NULL DEFAULT '',
    created_by       INTEGER REFERENCES user(id),
    created_at       TEXT NOT NULL,
    sent_at          TEXT
);
CREATE INDEX idx_notification_status ON notification(status);
CREATE UNIQUE INDEX uq_notification_ref ON notification(ref_key) WHERE ref_key <> '';
CREATE INDEX idx_audit_at ON audit_log(id);
"""

MIGRATION_4 = """
-- 동명이인 구분 표시(화면용). 이름이 유일하면 이름 그대로, 이름만 같으면 '이름(학년)',
-- 이름·학년이 모두 같으면 '이름(학년-A)', '이름(학년-B)' 순(등록 순서)으로 붙인다. 학교 등 개인정보는 사용하지 않는다.
CREATE INDEX idx_student_name ON student(name);
CREATE VIEW student_label AS
SELECT t.id AS student_id,
       CASE
         WHEN (SELECT COUNT(*) FROM student x WHERE x.name = t.name) = 1 THEN t.name
         WHEN (SELECT COUNT(*) FROM student x WHERE x.name = t.name AND x.grade = t.grade) = 1
              THEN t.name || '(' || CASE WHEN t.grade = '' THEN '학년 없음' ELSE t.grade END || ')'
         ELSE t.name || '(' || CASE WHEN t.grade = '' THEN '' ELSE t.grade || '-' END
              || CASE WHEN t.rn <= 26 THEN char(64 + t.rn) ELSE CAST(t.rn AS TEXT) END || ')'
       END AS label
  FROM (SELECT s.id, s.name, s.grade,
               (SELECT COUNT(*) FROM student x WHERE x.name = s.name AND x.grade = s.grade AND x.id <= s.id) AS rn
          FROM student s) t;
"""

MIGRATIONS = [MIGRATION_1, MIGRATION_2, MIGRATION_3, MIGRATION_4]

DEFAULT_SETTINGS = {
    "grace_leave_months": "3",   # 휴원 후 개인정보 열람 유예(개월)
    "grace_end_months": "1",     # 수강 종료 후 개인정보 열람 유예(개월)
    "auto_lock_minutes": "10",   # 무입력 자동 잠금(분)
    "academy_name": "학원",       # 알림 문구의 {학원명}
    "backup_keep": "30",         # 백업 보관 개수
    "backup_extra_dir": "",      # 추가 백업 폴더(외장 디스크·클라우드 동기화 폴더)
    "last_backup_audit_id": "0",  # 마지막 백업 시점의 수정 이력 번호 (변경 여부 판단용)
}

# 알림 문구 기본 틀. 사용 가능한 항목은 services/notifications.py 의 PLACEHOLDERS 참고.
DEFAULT_TEMPLATES = {
    "결석": "[{학원명}] {보호자}, 안녕하십니까. {날짜} 수업에 {내역} 학생이 결석하였기에 안내드립니다. "
            "사유나 보강 일정은 학원으로 연락 주시면 감사하겠습니다.",
    "미납": "[{학원명}] {보호자}, 안녕하십니까. 아래 수강료가 아직 납부되지 않아 안내드립니다.\n{내역}\n"
            "합계 {합계}\n확인 후 납부 부탁드립니다. 이미 납부하셨다면 양해 바랍니다.",
    "성적": "[{학원명}] {보호자}, 안녕하십니까. {학생} 학생의 {수업} {평가명}({날짜}) 결과는 {점수}입니다.",
}
