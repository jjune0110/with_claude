"""백업 복원. 반드시 프로그램을 종료한 뒤 실행하십시오.

사용법:  python restore.py            (backup 폴더의 목록에서 선택)
         python restore.py 파일명      (예: academy_20261117_093000.db)
복원 전에 현재 데이터를 data/academy_before_restore_날짜.db 로 보관합니다.
"""
import os
import shutil
import socket
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
DB = Path(os.environ.get("ACADEMY_DB") or BASE / "data" / "academy.db")
BACKUPS = Path(os.environ.get("ACADEMY_BACKUP_DIR") or BASE / "backup")


def running(port: int = 8765) -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def main() -> int:
    files = sorted((p for p in BACKUPS.glob("academy_*.db")), reverse=True) if BACKUPS.is_dir() else []
    if not files:
        print("복원할 백업 파일이 없습니다. (backup 폴더 확인)")
        return 1
    if running():
        print("프로그램이 실행 중입니다. 먼저 종료한 뒤 다시 실행하십시오.")
        return 1
    if len(sys.argv) > 1:
        chosen = BACKUPS / Path(sys.argv[1]).name
    else:
        for i, path in enumerate(files[:15], 1):
            print(f"{i:2d}. {path.name}  ({path.stat().st_size:,}바이트)")
        answer = input("복원할 번호를 입력하십시오 (취소: 엔터): ").strip()
        if not answer.isdigit() or not 1 <= int(answer) <= min(15, len(files)):
            print("취소했습니다.")
            return 0
        chosen = files[int(answer) - 1]
    if not chosen.is_file():
        print("파일을 찾을 수 없습니다:", chosen.name)
        return 1
    check = sqlite3.connect(str(chosen))
    try:
        ok = check.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        check.close()
    if not ok:
        print("선택한 백업 파일이 손상되었습니다. 다른 파일을 선택하십시오.")
        return 1
    if input(f"{chosen.name} 로 복원합니다. 현재 데이터는 보관됩니다. 계속하려면 '예'를 입력하십시오: ").strip() != "예":
        print("취소했습니다.")
        return 0
    DB.parent.mkdir(parents=True, exist_ok=True)
    if DB.exists():
        keep = DB.with_name(f"academy_before_restore_{datetime.now():%Y%m%d_%H%M%S}.db")
        shutil.copy2(DB, keep)
        print("현재 데이터 보관:", keep.name)
    shutil.copy2(chosen, DB)
    print("복원했습니다. 프로그램을 다시 실행하십시오.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
