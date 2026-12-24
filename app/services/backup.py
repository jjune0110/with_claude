"""백업. SQLite 온라인 백업으로 일관된 사본을 만들고 무결성을 검사한 뒤 오래된 사본을 정리한다.

- 자동: 프로그램 시작 시(마지막 백업이 24시간 이상 지났고 변경이 있을 때), 종료 시(변경이 있을 때)
- 수동: 설정 화면의 '지금 백업'
- 추가 백업 폴더(외장 디스크·클라우드 동기화 폴더)를 지정하면 같은 파일을 한 부 더 복사한다
- 복원: 프로그램을 종료한 뒤 `python restore.py` 를 사용한다
"""
from __future__ import annotations

import os
import re
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

from ..db import database
from . import audit, settings
from .common import PermissionDenied

NAME_RE = re.compile(r"^academy_\d{8}_\d{6}(_\d+)?\.db$")


class BackupError(Exception):
    pass


def backup_dir() -> Path:
    return Path(os.environ.get("ACADEMY_BACKUP_DIR") or (database.BASE_DIR / "backup"))


def _backup_files(folder: Path):
    """백업 파일을 오래된 순(수정 시각, 이름)으로 반환한다. 이름 순서가 아닌 시각 기준이라 같은 초에 여러 번 만들어도 안전하다."""
    if not folder.is_dir():
        return []
    files = [p for p in folder.iterdir() if NAME_RE.match(p.name) and p.is_file()]
    return sorted(files, key=lambda p: (p.stat().st_mtime_ns, p.name))


def list_backups(directory=None):
    folder = Path(directory) if directory else backup_dir()
    rows = []
    for path in reversed(_backup_files(folder)):
        stat = path.stat()
        rows.append({"name": path.name, "size": stat.st_size,
                     "modified": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S")})
    return rows


def _max_audit_id(conn) -> int:
    return conn.execute("SELECT COALESCE(MAX(id), 0) FROM audit_log").fetchone()[0]


def has_changes(conn) -> bool:
    return _max_audit_id(conn) > settings.get_int(conn, "last_backup_audit_id")


def _prune(folder: Path, keep: int, protect: Path | None = None) -> int:
    """오래된 백업을 지워 keep 개만 남긴다. 방금 만든 파일(protect)은 지우지 않는다."""
    files = _backup_files(folder)
    removed = 0
    for path in files:
        if len(files) - removed <= keep:
            break
        if protect is not None and path.name == protect.name:
            continue
        try:
            path.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def run_backup(conn, user_id=None, reason: str = "수동") -> dict:
    folder = backup_dir()
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path, n = folder / f"academy_{stamp}.db", 0
    while path.exists():
        n += 1
        path = folder / f"academy_{stamp}_{n}.db"
    conn.commit()
    target = sqlite3.connect(str(path))
    try:
        conn.backup(target)
    finally:
        target.close()
    check = sqlite3.connect(str(path))
    try:
        result = check.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        check.close()
    if result != "ok":
        path.unlink(missing_ok=True)
        raise BackupError("백업 파일의 무결성 검사에 실패했습니다. 디스크 상태를 확인하십시오.")

    errors = []
    extra = settings.get_text(conn, "backup_extra_dir")
    extra_path = None
    if extra:
        try:
            extra_folder = Path(extra)
            shutil.copy2(path, extra_folder / path.name)
            extra_path = str(extra_folder / path.name)
            _prune(extra_folder, settings.get_int(conn, "backup_keep"), extra_folder / path.name)
        except OSError as exc:
            errors.append(f"추가 폴더 복사 실패: {exc}")
    pruned = _prune(folder, settings.get_int(conn, "backup_keep"), path)

    with conn:
        audit.log(conn, user_id, "backup.run", path.name, f"{reason} / {path.stat().st_size}바이트")
        conn.execute("INSERT INTO setting(key, value) VALUES ('last_backup_audit_id', ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (str(_max_audit_id(conn)),))
    return {"name": path.name, "size": path.stat().st_size, "extra": extra_path, "errors": errors, "pruned": pruned}


def run_if_changed(conn, reason: str, min_age_hours: float | None = None):
    """변경이 있을 때만 백업한다. 시작 시에는 마지막 백업이 min_age_hours 이상 지났을 때만 한다."""
    if not has_changes(conn):
        return None
    if min_age_hours is not None:
        latest = list_backups()
        if latest:
            age = datetime.now() - datetime.strptime(latest[0]["modified"], "%Y-%m-%d %H:%M:%S")
            if age.total_seconds() < min_age_hours * 3600:
                return None
    return run_backup(conn, None, reason)


class BackupService:
    def __init__(self, conn, user):
        self.conn = conn
        self.user = user

    def _require_director(self) -> None:
        if not self.user.is_director:
            raise PermissionDenied("백업은 원장만 관리할 수 있습니다.")

    def overview(self) -> dict:
        self._require_director()
        extra = settings.get_text(self.conn, "backup_extra_dir")
        return {"backups": list_backups(), "keep": settings.get_int(self.conn, "backup_keep"),
                "extra_dir": extra, "extra_count": len(list_backups(extra)) if extra else 0,
                "dir": str(backup_dir()), "has_changes": has_changes(self.conn)}

    def run(self) -> dict:
        self._require_director()
        return run_backup(self.conn, self.user.id, "수동")
