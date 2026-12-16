# CinePass V4.1 電影院購票模擬系統

從兩家影城選片、挑座位，到付款、出票與後台核銷，CinePass 用一筆訂單示範 SQLite 如何避免同一場次的座位重複售出。前端使用 HTML、CSS、JavaScript，後端採用 Python、Flask 與 SQLite。場次、交易及票券皆為模擬，無實際扣款或入場效力。

**直接看簡報**　下載完整專案後，雙擊 [presentation/index.html](presentation/index.html) 可離線逐頁播放、查看講稿與資料庫教材。要操作購票系統，請依下方步驟啟動服務。

## 用 Docker 從零啟動

準備 Git、已啟動的 Docker Engine（Linux 容器模式）和 Docker Compose v2 或更新版。可使用 Docker Desktop 或 OrbStack。首次建置需連網下載 Python 基底映像和套件，主機不需另裝 Python 或 SQLite。私人倉庫需先取得讀取權，並在本機登入有權限的 GitHub 帳號。

### 1. 下載並建置

```sh
git clone https://github.com/kekekewww/CinePass.git
cd CinePass
docker compose version
docker compose up -d --build
docker compose ps
```

已有原始碼時直接在含有 `compose.yaml` 的目錄執行最後三行。初次啟動會在新資料卷建立資料表，匯入 **2 家影城、2 部電影、42 場次**。沒有預設帳號。等 `web` 顯示 `healthy` 後開啟下列網址。

- [會員購票](http://127.0.0.1:8080/)　選「登入／註冊」建立模擬會員。
- [管理後台](http://127.0.0.1:8080/admin.html)　先照下一節建立管理員。
- [健康檢查](http://127.0.0.1:8080/health)　正常會顯示 `{"status":"ok"}`。

### 2. 第一次建立管理員

```sh
docker compose exec web python -m flask --app backend.app:create_app create-admin operator
```

`operator` 是範例名稱，可換成尚未使用的帳號。依提示輸入兩次 8 至 128 字的專用密碼，輸入時螢幕不會顯示。已註冊的會員無法用此指令升級。使用不同瀏覽器或獨立設定檔區隔兩位會員與管理員，同一主機換埠仍可能共用登入狀態。

### 3. 示範購票

1. 在購票頁選《逆光航線》與台南大遠百，找尚未開始的場次。**預載日期固定為 2026 年 12 月 16–22 日**。日期已過時請先依[彩排指南第 5 節](docs/rehearsal.md#5-示範日期已過如何再跑)在後台新增未來場次和票價，重建資料庫不會推移日期。
2. 選一張全票及空位 F8，確認保留後在 300 秒內選「模擬付款成功」。到「我的訂單」查看票券，另一位會員可在同場查看已售座位。
3. 後台可查看統計與核銷結果。展示前請先暫停投影，再開啟票券或輸入票碼。重試後清空欄位並切回無碼頁面，再恢復投影。

### 4. 停止、重開與保留資料

```sh
docker compose stop
docker compose start
```

資料庫存放在容器內的 `/state/cinepass.sqlite3`，由 Compose 專案的 `cinepass-data` 命名卷保存。執行 `docker compose down` 也會保留資料卷，之後用 `docker compose up -d` 重建容器。**要保留資料就不要加 `-v`**。請沿用同一個專案名稱和目錄，改名可能會選到全新資料卷。

要核對當前容器的資料，可用以下唯讀指令。新庫應有 42 場、0 筆訂單和 0 張票。

```sh
docker compose exec -T web python -c "import sqlite3; db=sqlite3.connect('file:/state/cinepass.sqlite3?mode=ro',uri=True); print(db.execute('SELECT (SELECT count(*) FROM showtimes), (SELECT count(*) FROM orders), (SELECT count(*) FROM tickets)').fetchone())"
```

如需備份，在沒有其他人操作時執行。請每次使用新的目的檔名，妥善保管含帳戶資料的副本，勿加入版控。

```sh
docker compose exec web python deploy/dbcopy.py /state/cinepass.sqlite3 /state/copy-01.sqlite3
docker compose cp web:/state/copy-01.sqlite3 ./copy-01.sqlite3
```

### 常見問題

- **8080 已被使用**　在專案根目錄的 `.env` 加入一行 `CINEPASS_PORT=18080`，換成可用的埠號，再執行 `docker compose up -d --build`。網址一併改為 `http://127.0.0.1:18080/`。不要停止其他服務。
- **無法啟動**　先以 `docker info` 確認引擎可用。建置失敗時確認能下載 `python:3.12-slim` 和 Python 套件。若容器未就緒，用 `docker compose ps` 及 `docker compose logs --tail=50 web` 查看狀態和錯誤。
- **查不到剛才的訂單**　原始碼 Compose、手動 Python 和上台包的離線啟動器各有獨立資料庫。教材內的 5180 埠、範例容器名及查庫工具屬於其他啟動方式。使用本頁的 Compose 時請以上面的網址和唯讀指令為準。
- **使用範圍**　服務只綁定主機的 `127.0.0.1`，採 Flask 開發伺服器，適合課堂示範。請勿公開對外或輸入真實個資。

## 專案導覽

| 想查看的內容 | 檔案 |
| --- | --- |
| 可編輯簡報與投影版 | [補圖版 PPTX](presentation/CinePass-K3-R2-補圖版.pptx) · [PDF](presentation/CinePass-K3-R2-補圖版.pdf) |
| 講稿與問答 | [三人彩排稿](presentation/講者資料/01-三人離線彩排.md) · [逐頁備忘](presentation/講者資料/05-逐頁講者備忘稿.txt) · [問答與來源](presentation/講者資料/06-老師追問與來源.md) |
| 資料庫設計 | [ERD](presentation/資料庫/docs/erd.svg) · [16 張表的資料字典](docs/erd-data-dictionary.md) · [建表及觸發器](backend/schema.sql) · [查詢範例](docs/queries.sql) |
| 購票規則 | [衝突防護](docs/conflict-protection.md) · [一致性查詢](backend/check_consistency.sql) · [雙會員示範](docs/rehearsal.md) |
| 程式與素材 | [網站](frontend/) · [後端](backend/) · [模擬資料](data/catalog.json) · [匯入說明](docs/data-source-and-import.md) |
| 部署 | [Dockerfile](Dockerfile) · [Compose](compose.yaml) · [資料庫備份程式](deploy/dbcopy.py) · [不用 Docker 的本機安裝](QUICKSTART.md) |

網站使用 Trial1445，根目錄的 [SHA256SUMS](SHA256SUMS) 列出 32 個執行所需檔案。完整上台包已展開於 `presentation/`，保留其中原有的 Mac ARM64 離線備援包與[獨立清單](presentation/SHA256SUMS.txt)。從根目錄建置 Docker 不使用該備援映像。

## 重跑測試

在專案根目錄依 [QUICKSTART.md](QUICKSTART.md) 第 1 節建立 Python 3.12 虛擬環境並安裝套件即可，不必建立管理員或開站。測試會自建臨時資料庫，使用測試帳號與模擬時間。SQL 查核建議 SQLite 3.42 以上。

```sh
.venv/bin/python -B -m unittest discover -s backend -t . -p 'test_*.py'
```

若只查核資料結構，可在有 SQLite 命令列工具的終端機執行下列指令，預期看到 15 項結構檢查和 2 個時段算例。這些檢查使用記憶體資料庫，排場衝突由後端另行判斷。

```sh
sqlite3 -init /dev/null -bail :memory: ".read backend/schema.sql" ".read docs/constraint-check.sql"
```

## 附錄　手動 Python 啟動與離線安裝

本包提供 Python 原始碼、前端和本機素材。建議 Python 3.12，需支援 SQLite、venv、pip、hashlib.scrypt。指令採 macOS／Linux 終端機語法。套件列於 [requirements.txt](backend/requirements.txt)，含 Flask 3.1.3、qrcode 8.2。若要離線安裝，先備妥相容的 wheel 檔及所有相依套件，放在解壓目錄的 `wheels/`（自備）。將快速啟動的安裝行替換為

```sh
.venv/bin/python -m pip install --no-index --find-links ./wheels -r backend/requirements.txt
```

- 僅綁定本機 `127.0.0.1`，不對外開放。若 5180 已占用，請改埠，勿停止不明程序。停止自己的服務按 `Ctrl+C`。
- `CINEPASS_DB` 沒有預設值。以 `pwd -P` 取得實體絕對路徑。父目錄必須存在，資料庫與附屬檔不可經符號連結，勿放在 `frontend/` 或 `data/assets/`。
- 新終端機請重做快速啟動第 2 節。要從乾淨狀態重來，停機後改選一個全新檔名，再依第 1 節建立管理員並以相同新檔啟動。請保留舊庫。不要使用會清空交易的展示重置功能。
- 登入有效期 12 小時。若切換身分，重整核對目前帳號。註冊、登入與查詢身分回傳 `session_tag`，登出須附當頁取得的標記。舊分頁遇到身分變更應先重整。若登出後重整仍可查看個人資料，請關閉該獨立瀏覽環境並停止示範服務。
- 單機展示使用 Flask 開發伺服器及 SQLite，沒有 HTTPS 或正式營運保證。資料庫含帳號、密碼雜湊、登入紀錄與票碼，請勿分享或包回壓縮檔。

### 手動 Python 版備份與還原到另一個檔案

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
