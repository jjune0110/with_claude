"""설정값 조회·저장 (유예 기간, 자동 잠금 시간)."""
from __future__ import annotations

import os

from ..db.schema import DEFAULT_SETTINGS
from . import audit
from .common import PermissionDenied, ValidationError

LIMITS = {
    "grace_leave_months": (0, 36, "휴원 후 열람 유예(개월)"),
    "grace_end_months": (0, 36, "수강 종료 후 열람 유예(개월)"),
    "auto_lock_minutes": (1, 120, "자동 잠금 시간(분)"),
    "backup_keep": (1, 365, "백업 보관 개수"),
}
TEXT_LIMITS = {
    "academy_name": (1, 30, "학원 이름"),
    "backup_extra_dir": (0, 300, "추가 백업 폴더"),
}


def get_int(conn, key: str) -> int:
    row = conn.execute("SELECT value FROM setting WHERE key = ?", (key,)).fetchone()
    return int(row[0]) if row else int(DEFAULT_SETTINGS[key])


def parse_value(key: str, raw) -> int:
    low, high, label = LIMITS[key]
    try:
        value = int(str(raw).strip())
    except ValueError:
        raise ValidationError(f"{label}: 숫자를 입력하십시오.") from None
    if not low <= value <= high:
        raise ValidationError(f"{label}: {low}~{high} 사이로 입력하십시오.")
    return value


def set_int(conn, user, key: str, raw) -> int:
    if not user.is_director:
        raise PermissionDenied("설정은 원장만 변경할 수 있습니다.")
    value = parse_value(key, raw)
    with conn:
        conn.execute(
            "INSERT INTO setting(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )
        audit.log(conn, user.id, "setting.update", key, str(value))
    return value


def get_text(conn, key: str) -> str:
    row = conn.execute("SELECT value FROM setting WHERE key = ?", (key,)).fetchone()
    return row[0] if row else DEFAULT_SETTINGS.get(key, "")


def parse_text(key: str, raw) -> str:
    low, high, label = TEXT_LIMITS[key]
    value = ("" if raw is None else str(raw)).strip()
    if len(value) < low or len(value) > high:
        raise ValidationError(f"{label}: {low}~{high}자로 입력하십시오." if low else f"{label}: {high}자 이내로 입력하십시오.")
    if key == "backup_extra_dir" and value and not os.path.isdir(value):
        raise ValidationError("추가 백업 폴더: 존재하는 폴더 경로를 입력하십시오. (비우면 사용하지 않음)")
    return value


def set_text(conn, user, key: str, raw) -> str:
    if not user.is_director:
        raise PermissionDenied("설정은 원장만 변경할 수 있습니다.")
    value = parse_text(key, raw)
    with conn:
        conn.execute(
            "INSERT INTO setting(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value))
        audit.log(conn, user.id, "setting.update", key, value)
    return value


def get_all(conn) -> dict:
    out = {key: get_int(conn, key) for key in LIMITS}
    out.update({key: get_text(conn, key) for key in TEXT_LIMITS})
    return out


def set_many(conn, user, values: dict) -> dict:
    """모든 항목을 먼저 검증한 뒤에만 저장한다."""
    ints = {k: parse_value(k, values[k]) for k in LIMITS if k in values}
    texts = {k: parse_text(k, values[k]) for k in TEXT_LIMITS if k in values}
    for key, value in ints.items():
        set_int(conn, user, key, value)
    for key, value in texts.items():
        set_text(conn, user, key, value)
    return get_all(conn)
