# CinePass V4.1 本機快速啟動

**全程模擬。** 不連影城、不扣款、票券不能入場。請用虛構帳號和專用密碼。適用 macOS／Linux 終端機，建議使用支援 scrypt 的 Python 3.12。初次安裝需有套件來源或事先備妥套件，執行時可離線。

## 1. 第一次設定

完整解壓後，在同時看得到 `backend/`、`data/`、`frontend/` 的目錄開終端機，逐段執行。出錯先停下處理。

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements.txt
mkdir -p instance
```

若不能連網，請用已備妥的相容套件安裝，見 [本機說明](README.md)。新建資料庫請使用自己的非公開資料夾，避免符號連結。

```sh
export CINEPASS_DB="$(pwd -P)/instance/cinepass.sqlite3"
export CINEPASS_DEMO=0
.venv/bin/python -B -m flask --app backend.app:create_app create-admin operator
```

依提示輸入兩次 8 至 128 字的專用密碼，輸入時不顯示。看到「管理員已建立」再繼續。新庫第一次建立時會匯入 42 場模擬資料。每個庫只需建一次管理員，沒有預設密碼。已存在的會員無法靠這條指令升級。

## 2. 每次啟動

回到同一目錄。若改用其他庫，請同步調整檔名。示範使用本機 5180 埠，若被占用請換空埠並同步改網址。

```sh
export CINEPASS_DB="$(pwd -P)/instance/cinepass.sqlite3"
export CINEPASS_DEMO=0
.venv/bin/python -B -m flask --app backend.app:create_app run --host 127.0.0.1 --port 5180 --no-reload --no-debugger
```

保留終端機視窗。開啟 [健康檢查](http://127.0.0.1:5180/health)，預期看到 `{"status":"ok"}`。請透過以下網址操作，勿直接雙擊 HTML。結束時回終端機按 `Ctrl+C`。

## 3. 登入與示範

同一瀏覽器設定檔的分頁會共用登入資料，換埠也不能隔離身分。建議分別使用普通視窗、無痕視窗、另一個瀏覽器。多個無痕視窗可能共用登入。

1. 在 [購票頁](http://127.0.0.1:5180/) 選「登入／註冊」→「註冊新帳號」→「註冊並登入」。例用 `guest1`，另一個獨立環境註冊 `guest2`。帳號限 3 至 32 個英數字或 `_.-`，密碼長度同管理員。下次直接登入。
2. 在第三個獨立環境開 [管理後台](http://127.0.0.1:5180/admin.html)，以 `operator` 和自設密碼登入。
3. 選《逆光航線》台南大遠百威秀影城，範例場次為台灣時間 2026-12-17 19:30。**若已開演，先按 [示範指南第 5 節](docs/rehearsal.md) 新增未來場次與票價**。換新庫不會更新日期。
4. 會員一選全票 1 張、F8，確認保留，300 秒內選「模擬付款成功」。會員二查看同場 F8 已售，再選全票 2 張、F5 和 F6，保留並模擬付款。座位已占用時換其他空位。
5. 管理員在「票券核銷」貼入第一張票碼並核銷，再次輸入同碼應被拒絕。會員一重開「我的訂單」查看票券狀態。離開前登出並重新整理確認，尤其是共用電腦。

若有空位卻顯示「暫停售票」，先看管理後台的「排場待處理」，再依[影廳查核示例第 5 節](docs/conflict-protection.md)分辨同編號撞場及同名待查。

只需核對資料表時，直接按[第 6 節](docs/conflict-protection.md)執行記憶體查核，毋須啟動網站。
