# CinePass V4.1 本機模擬購票

**教師查核**　無須建立帳號或連線。從解壓後的 `CinePass` 目錄，按[衝突防護第 6 節](docs/conflict-protection.md)在記憶體查核資料結構。第 3 節另列 C1 至 C15 的交易規則，排場衝突由後端保障。

**要操作網站**　先看 [快速啟動](QUICKSTART.md)，從解壓目錄建立虛擬環境、管理員與會員，啟動本機服務。場次、票價、座位、付款與票券都是模擬，沒有真實金流或入場效力。文件描述操作與預期結果，不代表已完成驗收。

- [雙會員示範](docs/rehearsal.md) 包含 F8、F5＋F6、核銷與日期過後新增場次。
- [資料來源與匯入](docs/data-source-and-import.md) 說明 [模擬目錄](data/catalog.json) 和重匯限制。
- [ERD 與 16 張表的資料字典](docs/erd-data-dictionary.md) 附 [唯讀查詢](docs/queries.sql) 執行方式。
- [衝突防護](docs/conflict-protection.md) 說明 [結構與觸發器](backend/schema.sql)、[唯讀結構查核](docs/constraint-check.sql) 和 [一致性查詢](backend/check_consistency.sql)。

## 環境與啟停

本包提供 Python 原始碼、前端和本機素材。建議 Python 3.12，需支援 SQLite、venv、pip、hashlib.scrypt。指令採 macOS／Linux 終端機語法。套件列於 [requirements.txt](backend/requirements.txt)，含 Flask 3.1.3、qrcode 8.2。若要離線安裝，先備妥相容的 wheel 檔及所有相依套件，放在解壓目錄的 `wheels/`（自備）。將快速啟動的安裝行替換為

```sh
.venv/bin/python -m pip install --no-index --find-links ./wheels -r backend/requirements.txt
```

- 僅綁定本機 `127.0.0.1`，不對外開放。若 5180 已占用，請改埠，勿停止不明程序。停止自己的服務按 `Ctrl+C`。
- `CINEPASS_DB` 沒有預設值。以 `pwd -P` 取得實體絕對路徑。父目錄必須存在，資料庫與附屬檔不可經符號連結，勿放在 `frontend/` 或 `data/assets/`。
- 新終端機請重做快速啟動第 2 節。要從乾淨狀態重來，停機後改選一個全新檔名，再依第 1 節建立管理員並以相同新檔啟動。請保留舊庫。不要使用會清空交易的展示重置功能。
- 登入有效期 12 小時。若切換身分，重整核對目前帳號。註冊、登入與查詢身分回傳 `session_tag`，登出須附當頁取得的標記。舊分頁遇到身分變更應先重整。若登出後重整仍可查看個人資料，請關閉該獨立瀏覽環境並停止示範服務。
- 單機展示使用 Flask 開發伺服器及 SQLite，沒有 HTTPS 或正式營運保證。資料庫含帳號、密碼雜湊、登入紀錄與票碼，請勿分享或包回壓縮檔。

## 備份與還原到另一個檔案

停止服務，在同一終端機、同一解壓目錄操作。先用 `echo "$CINEPASS_DB"` 核對來源，僅接受本目錄 `instance/` 下的實體檔。以下以唯讀方式開來源，使用 SQLite 備份，檢查副本並以硬連結建立新檔，已有同名檔或附屬檔就停止。只適用支援硬連結的本機檔案系統。請勿同時啟動其他寫入者。

```sh
stamp=$(date +%Y%m%d-%H%M%S)
.venv/bin/python -IB - "$CINEPASS_DB" "$(pwd -P)/instance/backup-$stamp.sqlite3" <<'PY'
import os, shutil, sqlite3, sys, tempfile
from contextlib import closing
from pathlib import Path

src, dst = Path(sys.argv[1]), Path(sys.argv[2])
if not src.is_absolute() or not src.is_file() or src.resolve()!=src or src.parent!=dst.parent or dst.parent.resolve()!=dst.parent:
    sys.exit("請選用此解壓目錄下 instance 內的實體資料庫檔。")
if any(Path(f"{src}{s}").is_symlink() for s in ("-wal","-shm","-journal")):
    sys.exit("資料庫附屬檔不可為符號連結")
os.umask(0o077)
if not src.is_file():
    sys.exit(f"找不到目前的資料庫（請先 export CINEPASS_DB）：{sys.argv[1] or '（未設定）'}")
if any(os.path.lexists(f"{dst}{s}") for s in ("", "-wal", "-shm", "-journal")):
    sys.exit(f"備份檔已存在，不覆蓋：{dst}\n請換一個檔名再執行。")
stage = Path(tempfile.mkdtemp(dir=dst.parent, prefix=".backup-"))
try:
    tmp = stage / "copy.sqlite3"
    with closing(sqlite3.connect(src.as_uri() + "?mode=ro", uri=True)) as a, closing(sqlite3.connect(tmp)) as b:
        a.backup(b)
        b.execute("PRAGMA journal_mode=DELETE")
        if b.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or b.execute("PRAGMA foreign_key_check").fetchall():
            sys.exit("副本完整性檢查失敗，沒有留下備份檔。")
        users = b.execute("SELECT count(*) FROM users").fetchone()[0]
        orders = b.execute("SELECT count(*) FROM orders").fetchone()[0]
    try:
        os.link(tmp, dst)        # 目標已存在時會失敗，不會覆蓋
    except FileExistsError:
        sys.exit(f"備份檔已存在，不覆蓋：{dst}\n請換一個檔名再執行。")
finally:
    shutil.rmtree(stage, ignore_errors=True)
print(f"備份完成：{dst}\n來源：{src}\n副本檢查：integrity_check ok、foreign_key_check 無問題；帳號 {users}、訂單 {orders}")
PY
```

確認顯示「備份完成」、來源及副本路徑。**還原時保留原備份**，先把 `CINEPASS_DB` 設為該備份的完整實體路徑，再執行上方同一段程式產生另一份新副本。將快速啟動第 2 節的檔名改為這份新副本的檔名，再啟動並核對帳號及訂單。備份會保留當時的登入紀錄，請以乾淨的瀏覽器環境操作。還原不會重算保留期限或更新場次日期。
