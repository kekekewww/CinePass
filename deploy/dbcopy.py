"""Back up a live CinePass database or restore it to a new file."""

import argparse
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import stat
from tempfile import TemporaryDirectory


def check_path(path, *, destination):
    for directory in reversed(path.parents):
        if directory.name == ".." or not stat.S_ISDIR(directory.lstat().st_mode):
            raise ValueError(f"需要實體目錄，請勿使用連結或 .. 路徑：{directory}")
    for suffix in ("", "-wal", "-shm", "-journal"):
        file = Path(str(path) + suffix)
        try:
            info = file.lstat()
        except FileNotFoundError:
            if not destination and not suffix:
                raise
            continue
        if destination:
            raise FileExistsError(f"目的檔或附屬檔已存在：{file}")
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f"來源必須是一般檔案，禁止連結：{file}")
        if not suffix and not info.st_size:
            raise ValueError("來源是空檔")


def copy_database(src, dest):
    check_path(src, destination=False)
    check_path(dest, destination=True)
    # Stage on the destination filesystem. Publish only a verified snapshot.
    with TemporaryDirectory(dir=dest.parent, prefix=".dbcopy-") as staging:
        snapshot = Path(staging) / "snapshot.db"
        snapshot.touch(mode=0o600, exist_ok=False)
        with closing(sqlite3.connect(snapshot)) as target:
            with closing(sqlite3.connect(src.as_uri() + "?mode=ro", uri=True)) as source:
                source.backup(target, pages=256)
            if target.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
                raise ValueError("無法建立獨立資料庫檔")
            if target.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("資料庫完整性檢查失敗")
            if not target.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name NOT GLOB 'sqlite_*' LIMIT 1"
            ).fetchone():
                raise ValueError("來源資料庫沒有使用者資料表")
            if target.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("資料庫外鍵檢查失敗")
        check_path(dest, destination=True)
        os.link(snapshot, dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="SQLite 線上備份或另庫還原，目的檔不可存在")
    parser.add_argument("SRC", type=Path)
    parser.add_argument("DEST", type=Path)
    args = parser.parse_args()
    try:
        copy_database(Path.cwd() / args.SRC, Path.cwd() / args.DEST)
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"複製失敗：{error}\n")
    print(f"完整性與外鍵檢查通過：{args.DEST}")
