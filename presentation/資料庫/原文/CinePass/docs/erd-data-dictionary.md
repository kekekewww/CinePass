# CinePass V4.1 資料庫：ERD 與資料字典

本文件說明可攜包內 SQLite 資料庫的結構。結構定義就是包內的 `backend/schema.sql`，共 **16 張表**。所有資料皆為**模擬**（付款、票券、場次、票價都不是真的）。

- 讀者：想看資料庫長什麼樣子、想自己查資料的人。不需要會寫程式，但需要能打開終端機。
- 對照檔：`backend/schema.sql`（結構）、`data/catalog.json`（初始資料）、`docs/queries.sql`（可直接執行的唯讀查詢）。
## 0. 怎麼執行 `docs/queries.sql`

只想核對結構時請用[記憶體查核](conflict-protection.md)第 6 節。若要對照剛才的交易，請先辨識啟動方式。同一個 5180 埠可對應不同資料庫，切勿為查詢而另啟服務。查詢可能顯示帳號、訂單與稽核資料，請先停止投影。

在解壓後的 `CinePass` 目錄執行，請使用支援 JSON 的 SQLite 3.42 或更新版本。以下方式只選一種。檔案或容器不存在、路徑不確定或出錯就停止，勿建立空庫替代。

- 原始碼手動啟動依[快速啟動](../QUICKSTART.md)第 2 節核對原來的 `CINEPASS_DB`。若沿用範例位置，在查詢終端機執行 `export CINEPASS_DB="$(pwd -P)/instance/cinepass.sqlite3"`。
- 用外層 `start-trial.sh` 啟動時，資料留在啟動器旁的 `local-trial1445/trial.sqlite3`。若直接把內包解壓在啟動器旁，從 `CinePass` 執行 `export CINEPASS_DB="$(cd .. && pwd -P)/local-trial1445/trial.sqlite3"`。另處解壓時請改指向原啟動器旁的實際檔案。
- 用外包 Docker 指令啟動時，資料在命名卷 `cinepass-1445-state`。只對本次已確認的 `cinepass-1445-local` 容器執行以下彙總，跳過方法 A、B。若採其他部署方式，請依其專用指引操作。

```sh
docker exec cinepass-1445-local python -IB -c "import sqlite3; c=sqlite3.connect('file:/state/cinepass.sqlite3?mode=ro',uri=True); print(c.execute('SELECT COUNT(*), COALESCE(SUM(amount),0), (SELECT COUNT(*) FROM tickets), (SELECT COUNT(redeemed_at) FROM tickets) FROM payments WHERE status=?',('success',)).fetchone())"
```

只做一次雙會員示範，從零交易開始時，預期為 `(2, 900, 3, 1)`，依序為成功付款筆數、金額、票數及已核銷票數。

**主機檔案方式**　請先執行 `printf '%s\n' "$CINEPASS_DB"` 核對實體路徑。下列方法只讀取現有資料。

**方法 A：有 `sqlite3` 命令列工具**（macOS 內建）

```sh
sqlite3 -readonly -bail -header -column "${CINEPASS_DB:?請先指定本次示範庫}" < docs/queries.sql
```

只想看其中一段：用編輯器複製該段（`-- Q10 …` 到分號）貼進 `sqlite3 -readonly -bail -header -column "${CINEPASS_DB:?請先指定本次示範庫}"`。

**方法 B：只有 Python**（用已裝好套件的虛擬環境，`python` 即 Python 3.12）

```sh
.venv/bin/python -IB - "${CINEPASS_DB:?請先指定本次示範庫}" docs/queries.sql <<'EOF'
import pathlib, re, sqlite3, sys
db = sqlite3.connect(pathlib.Path(sys.argv[1]).resolve().as_uri() + "?mode=ro", uri=True)
buf = ""
for line in open(sys.argv[2], encoding="utf-8"):
    buf += line
    if sqlite3.complete_statement(buf):
        cur = db.execute(buf)
        rows = cur.fetchall()
        hit = re.search(r"(?:Q\d+ [^=\n]+|-- (C\d+ [^\n]+))", buf)
        print("\n== " + ((hit.group(1) or hit.group(0)).strip() if hit else "(查詢)"))
        if cur.description:
            print(" | ".join(d[0] for d in cur.description))
        for r in rows:
            print(" | ".join("" if v is None else str(v) for v in r))
        buf = ""
EOF
```

- `mode=ro` 讓連線是唯讀的；就算誤打了寫入指令也會被拒絕。
- 伺服器運作中也可以查（只讀），但你看到的是查詢那一瞬間的資料。
- 查詢結果列數為 0 的「一致性檢查」（Q19）代表沒有發現問題。

## 1. ERD

```mermaid
erDiagram
    users ||--o{ sessions : "登入"
    users ||--o{ orders : "下單"
    users |o--o{ tickets : "核銷(redeemed_by)"
    users |o--o{ import_logs : "匯入者"
    users |o--o{ audit_logs : "操作者"
    cinemas ||--o{ auditoriums : "擁有"
    cinemas ||--o{ showtimes : "放映於"
    auditoriums ||--o{ seats : "含"
    auditoriums ||--o{ showtimes : "使用(複合外鍵)"
    movies ||--o{ showtimes : "放映"
    showtimes ||--o{ ticket_prices : "票價"
    showtimes ||--o| seat_snapshots : "首次座位圖"
    showtimes ||--o{ orders : "被訂購"
    seat_snapshots ||--o{ showtime_seats : "每場每座"
    seats ||--o{ showtime_seats : "座位"
    orders |o--o{ showtime_seats : "占用(held/sold)"
    orders ||--o{ order_items : "明細"
    orders ||--o| payments : "付款(最多一筆)"
    order_items ||--o| tickets : "一座一票"
    seats ||--o{ order_items : "座位"
    ticket_prices ||--o{ order_items : "票種"

    users { int id PK
        text username UK
        text role
        int active }
    sessions { text digest PK
        int user_id FK
        real expires_at }
    cinemas { int id PK
        text name
        text external_id }
    auditoriums { int id PK
        int cinema_id FK
        text layout }
    seats { int id PK
        int auditorium_id FK
        text label }
    movies { int id PK
        text title
        text poster }
    showtimes { int id PK
        int cinema_id FK
        int auditorium_id FK
        int movie_id FK
        text starts_at
        int surcharge }
    ticket_prices { int id PK
        int showtime_id FK
        text name
        int amount }
    seat_snapshots { int id PK
        int showtime_id UK
        text unavailable }
    showtime_seats { int showtime_id PK
        int seat_id PK
        text status
        int order_id FK }
    orders { int id PK
        int user_id FK
        int showtime_id FK
        text status
        int total
        real expires_at }
    order_items { int id PK
        int order_id FK
        int seat_id FK
        int price_id FK
        int unit_price }
    payments { int id PK
        int order_id UK
        text status
        int amount }
    tickets { int id PK
        int item_id UK
        text token UK
        real redeemed_at }
    import_logs { int id PK
        text digest
        text status }
    audit_logs { int id PK
        text action }
```

怎麼讀：

- `||--o{` 是「一對多」（一個在左邊，零個或多個在右邊）；`||--o|` 是「一對零或一」。
- 圖中只畫主要欄位；完整欄位在 §3。
- `showtime_seats` 是「某一場的某一個座位」的目前狀態，是搶位時被鎖定的那張表。

### 1.1 資料怎麼流動（一句話版）

`data/catalog.json` →（首次啟動或管理員匯入）→ cinemas／auditoriums／movies／showtimes／ticket_prices／seat_snapshots／seats／showtime_seats。會員下單 → orders＋order_items，同時把 showtime_seats 的座位標成 `held`；付款成功 → orders `paid`、座位 `sold`、payments＋tickets 出現；管理員核銷 → tickets 寫入核銷時間。

## 2. 關聯一覽

| 從（子表.欄位） | 到（父表.欄位） | 基數與說明 |
| --- | --- | --- |
| sessions.user_id | users.id | 一個會員可有多個登入階段 |
| auditoriums.cinema_id | cinemas.id | 一間影城有多個廳（模擬資料：各 1 廳） |
| seats.auditorium_id | auditoriums.id | 一個廳有多個座位（模擬資料：80 席） |
| showtimes.cinema_id、auditorium_id | auditoriums.(cinema_id, id) 複合外鍵 | 確保「場次的廳」真的屬於「場次的影城」 |
| showtimes.cinema_id | cinemas.id | 一間影城多個場次 |
| showtimes.movie_id | movies.id | 一部電影多個場次 |
| ticket_prices.showtime_id | showtimes.id | 一場多種票價（模擬資料：全票、學生、敬老各一筆） |
| seat_snapshots.showtime_id | showtimes.id（唯一） | 一場只有一份「第一次成功的座位圖」，建立後禁止更新 |
| showtime_seats.showtime_id | seat_snapshots.showtime_id | 沒有座位圖的場次不會有座位狀態列 |
| showtime_seats.seat_id | seats.id | 主鍵為（showtime_id, seat_id）：一場一座一列 |
| showtime_seats.(order_id, showtime_id) | orders.(id, showtime_id) 複合外鍵 | 座位只能被「同一場」的訂單占用 |
| orders.user_id | users.id | 一個會員多張訂單 |
| orders.showtime_id | showtimes.id | 一張訂單只屬於一個場次 |
| order_items.order_id | orders.id | 一張訂單多個座位（每席一列） |
| order_items.seat_id、price_id | seats.id、ticket_prices.id | 每席記錄座位與票種；單價另存快照 |
| payments.order_id | orders.id（唯一） | 一張訂單最多一筆付款紀錄 |
| tickets.item_id | order_items.id（唯一） | 一席一票，付款成功才出票 |
| tickets.redeemed_by | users.id | 核銷者（管理員）；未核銷為空 |
| import_logs.user_id、audit_logs.user_id | users.id | 為空代表系統自動（啟動匯入） |

## 3. 資料字典

欄位表欄位意義：**必填**＝`NOT NULL`（✓）；`—` 表示可為空（或主鍵由資料庫自動產生）。時間欄位型別為 `REAL` 者是 Unix 秒數（UTC）；`TEXT` 的 `starts_at`、`captured_at` 是帶 `+08:00` 的 ISO 8601 文字。金額一律是**整數新台幣**。

### 3.1 users（會員與管理員）

| 欄位 | 型別 | 必填 | 預設 | 鍵／約束 | 說明 |
| --- | --- | --- | --- | --- | --- |
| id | INTEGER | — | — | 主鍵（自動遞增） | 會員編號 |
| username | TEXT | ✓ | — | 唯一，不分大小寫 | 帳號，3–32 個英數字、底線、點、連字號 |
| password_hash | TEXT | ✓ | — | — | 密碼雜湊（Werkzeug `generate_password_hash`），不可還原；本包文件與查詢都不顯示它 |
| role | TEXT | ✓ | 'member' | CHECK：member、admin | 會員或管理員 |
| active | INTEGER | ✓ | 1 | CHECK：0、1 | 1 可登入；0 已停用（無法登入） |
| created_at | REAL | ✓ | — | — | 建立時間（Unix 秒） |

### 3.2 sessions（登入階段）

| 欄位 | 型別 | 必填 | 預設 | 鍵／約束 | 說明 |
| --- | --- | --- | --- | --- | --- |
| digest | TEXT | ✓ | — | 主鍵 | 瀏覽器 cookie 內權杖的 SHA-256；資料庫不存原始權杖 |
| user_id | INTEGER | ✓ | — | 外鍵 → users.id；有索引 session_owner | 屬於哪位會員 |
| expires_at | REAL | ✓ | — | — | 到期時間（Unix 秒），登入後 12 小時 |

`session_tag` 是從會話識別值衍生的當頁登入標記，不是資料表欄位，不能取代 cookie。

### 3.3 cinemas（影城）

| 欄位 | 型別 | 必填 | 預設 | 鍵／約束 | 說明 |
| --- | --- | --- | --- | --- | --- |
| id | INTEGER | — | — | 主鍵（自動遞增） | 影城編號（下單與 API 使用此編號） |
| name | TEXT | ✓ | — | — | 影城名稱（模擬資料沿用「台南大遠百威秀影城」「台南 FOCUS 威秀影城」做展示，內容為模擬） |
| source | TEXT | ✓ | 'simulated' | 與 external_id 組合唯一 | 資料來源；本版只有 simulated（模擬） |
| external_id | TEXT | — | — | 與 source 組合唯一 | 目錄檔內的代號，例如 sim-15 |
| active | INTEGER | ✓ | 1 | CHECK：0、1 | 0 代表已軟刪除 |

### 3.4 auditoriums（影廳）

| 欄位 | 型別 | 必填 | 預設 | 鍵／約束 | 說明 |
| --- | --- | --- | --- | --- | --- |
| id | INTEGER | — | — | 主鍵（自動遞增） | 影廳編號 |
| cinema_id | INTEGER | ✓ | — | 外鍵 → cinemas.id | 屬於哪間影城 |
| name | TEXT | ✓ | — | — | 廳名，例如「模擬一廳」 |
| layout | TEXT | ✓ | — | — | 座位圖，JSON 文字：由銀幕往後逐列，列內由左至右；`null` 是走道（不是座位） |
| source | TEXT | ✓ | 'simulated' | 與 external_id 組合唯一 | 資料來源 |
| external_id | TEXT | — | — | 與 source 組合唯一 | 目錄檔代號，例如 sim-15-1 |
| active | INTEGER | ✓ | 1 | CHECK：0、1 | 0 代表已軟刪除 |

另有唯一約束（id, cinema_id），讓 showtimes 的複合外鍵可以引用。

### 3.5 seats（座位）

| 欄位 | 型別 | 必填 | 預設 | 鍵／約束 | 說明 |
| --- | --- | --- | --- | --- | --- |
| id | INTEGER | — | — | 主鍵（自動遞增） | 座位編號（下單用此編號；全新庫中，目標場次 F5、F6、F8 依序是 55、56、58） |
| auditorium_id | INTEGER | ✓ | — | 外鍵 → auditoriums.id；與 label 組合唯一 | 所屬影廳 |
| label | TEXT | ✓ | — | 與 auditorium_id 組合唯一 | 座位標籤，例如 F8（F 排第 8 號） |

模擬資料：每廳 8 排（A–H）、每排 10 席，共 80 席；排內有走道（無座位列）。

### 3.6 movies（電影）

| 欄位 | 型別 | 必填 | 預設 | 鍵／約束 | 說明 |
| --- | --- | --- | --- | --- | --- |
| id | INTEGER | — | — | 主鍵（自動遞增） | 電影編號 |
| title | TEXT | ✓ | — | — | 片名（模擬：逆光航線、潮汐書店） |
| duration_minutes | INTEGER | — | — | — | 片長（分鐘） |
| rating | TEXT | — | — | — | 分級 |
| synopsis | TEXT | — | — | — | 簡介（虛構） |
| poster | TEXT | — | — | — | 海報的相對路徑，例如 assets/sim-light.svg；網頁只供應包內兩張海報 |
| source | TEXT | ✓ | 'simulated' | 與 external_id 組合唯一 | 資料來源 |
| external_id | TEXT | — | — | 與 source 組合唯一 | 目錄檔代號，例如 sim-light |
| active | INTEGER | ✓ | 1 | CHECK：0、1 | 0 代表已軟刪除 |

### 3.7 showtimes（場次）

| 欄位 | 型別 | 必填 | 預設 | 鍵／約束 | 說明 |
| --- | --- | --- | --- | --- | --- |
| id | INTEGER | — | — | 主鍵（自動遞增） | 場次編號（下單用） |
| cinema_id | INTEGER | ✓ | — | 外鍵 → cinemas.id；也是複合外鍵 → auditoriums.(id, cinema_id) 的一部分 | 影城 |
| auditorium_id | INTEGER | ✓ | — | 複合外鍵 → auditoriums.(id, cinema_id) | 影廳（必須屬於上列影城） |
| movie_id | INTEGER | ✓ | — | 外鍵 → movies.id | 電影 |
| starts_at | TEXT | ✓ | — | 有索引 schedule（starts_at, movie_id, cinema_id） | 開演時間，ISO 8601，+08:00（台北時間） |
| version | TEXT | ✓ | — | — | 版本，例如「2D 國語」「3D 國語」 |
| surcharge | INTEGER | — | 0 | CHECK：≥ 0 | 該場已含在票價內的加價（2D 為 0；3D 為 40）。**僅供顯示，不要再加到票價上** |
| seat_status | TEXT | ✓ | 'ok' | — | 座位資料狀態：ok、unpublished、read_failed、stopped_same_host（匯入程式驗證，資料庫本身不限制） |
| price_status | TEXT | ✓ | 'ok' | — | 票價資料狀態，值同上；非 ok 的場次不可訂票 |
| source | TEXT | ✓ | 'simulated' | 與 cinema_id、external_id 組合唯一 | 資料來源 |
| external_id | TEXT | — | — | 同上 | 目錄檔代號，例如 sim-15-1-20261217-1930（大遠百 2026-12-17 19:30） |
| active | INTEGER | ✓ | 1 | CHECK：0、1 | 0 代表已軟刪除 |

### 3.8 ticket_prices（票價）

| 欄位 | 型別 | 必填 | 預設 | 鍵／約束 | 說明 |
| --- | --- | --- | --- | --- | --- |
| id | INTEGER | — | — | 主鍵（自動遞增） | 票價編號（下單時的 price_id） |
| showtime_id | INTEGER | ✓ | — | 外鍵 → showtimes.id；與 name 組合唯一 | 哪一場 |
| name | TEXT | ✓ | — | 與 showtime_id 組合唯一 | 票種：adult 全票、student 學生、senior 敬老 |
| amount | INTEGER | ✓ | — | CHECK：必須是整數且 ≥ 0 | 該票種的單價（新台幣整數，**已含加價**） |
| active | INTEGER | ✓ | 1 | CHECK：0、1 | 0 代表已停用 |

模擬資料的票價：大遠百 2D 全票 300／學生 270／敬老 150；3D 為 340／310／190；FOCUS 2D 280／250／140；3D 320／290／180。

### 3.9 seat_snapshots（首次座位圖快照）

| 欄位 | 型別 | 必填 | 預設 | 鍵／約束 | 說明 |
| --- | --- | --- | --- | --- | --- |
| id | INTEGER | — | — | 主鍵（自動遞增） | 快照編號 |
| showtime_id | INTEGER | ✓ | — | 外鍵 → showtimes.id；**唯一** | 一場只有一份快照 |
| captured_at | TEXT | ✓ | — | — | 快照時間（ISO 8601）。模擬資料是固定的情境時間，不是從任何網站取得的時間 |
| layout | TEXT | ✓ | — | — | 當時的座位圖（JSON，同 auditoriums.layout） |
| unavailable | TEXT | ✓ | — | — | 初始「不可選」座位標籤的 JSON 陣列，例如 ["B2","C3","D8"]。不可選不等於已售 |

觸發器 `snapshot_immutable`：任何 `UPDATE` 都會被拒絕（錯誤訊息 `immutable snapshot`），所以快照建立後不能被改寫。

### 3.10 showtime_seats（每場每座的目前狀態）

| 欄位 | 型別 | 必填 | 預設 | 鍵／約束 | 說明 |
| --- | --- | --- | --- | --- | --- |
| showtime_id | INTEGER | ✓ | — | 主鍵（與 seat_id 組成）；外鍵 → seat_snapshots.showtime_id；也是複合外鍵 → orders.(id, showtime_id) 的一部分 | 場次 |
| seat_id | INTEGER | ✓ | — | 主鍵（與 showtime_id 組成）；外鍵 → seats.id | 座位 |
| status | TEXT | ✓ | — | CHECK：available、unavailable、held、sold | 可選／初始不可選／保留中／已售（本機模擬） |
| order_id | INTEGER | — | — | 複合外鍵 → orders.(id, showtime_id)；索引 holder | 占用它的訂單；`held`、`sold` 時必填，其他狀態必須為空 |

約束：`CHECK ((status IN ('held','sold')) = (order_id IS NOT NULL))`。全新庫每場 80 列，全庫 3360 列（其中 112 列初始為 unavailable）。

### 3.11 orders（訂單）

| 欄位 | 型別 | 必填 | 預設 | 鍵／約束 | 說明 |
| --- | --- | --- | --- | --- | --- |
| id | INTEGER | — | — | 主鍵（自動遞增） | 訂單編號 |
| user_id | INTEGER | ✓ | — | 外鍵 → users.id；有索引 member_history（user_id, id） | 下單會員 |
| showtime_id | INTEGER | ✓ | — | 外鍵 → showtimes.id；與 id 組合唯一 | 場次 |
| status | TEXT | ✓ | — | CHECK：held、paid、expired、cancelled、failed；有索引 pending（status, expires_at） | 見 §5 狀態 |
| total | INTEGER | ✓ | — | CHECK：≥ 0 | 總額（新台幣整數）= 明細單價合計 |
| created_at | REAL | ✓ | — | — | 建立時間（Unix 秒） |
| expires_at | REAL | ✓ | — | — | 保留到期時間 = 建立時間 + 300 秒 |
| updated_at | REAL | ✓ | — | — | 最後狀態變更時間 |

### 3.12 order_items（訂單明細，每個座位一列）

| 欄位 | 型別 | 必填 | 預設 | 鍵／約束 | 說明 |
| --- | --- | --- | --- | --- | --- |
| id | INTEGER | — | — | 主鍵（自動遞增） | 明細編號 |
| order_id | INTEGER | ✓ | — | 外鍵 → orders.id；與 seat_id 組合唯一 | 所屬訂單 |
| seat_id | INTEGER | ✓ | — | 外鍵 → seats.id | 座位 |
| price_id | INTEGER | ✓ | — | 外鍵 → ticket_prices.id | 票種 |
| unit_price | INTEGER | ✓ | — | CHECK：≥ 0 | 下單當下的單價快照（之後改票價不影響舊單） |
| price_name | TEXT | ✓ | — | — | 下單當下的票種名稱快照 |

### 3.13 payments（模擬付款）

| 欄位 | 型別 | 必填 | 預設 | 鍵／約束 | 說明 |
| --- | --- | --- | --- | --- | --- |
| id | INTEGER | — | — | 主鍵（自動遞增） | 付款編號 |
| order_id | INTEGER | ✓ | — | 外鍵 → orders.id；**唯一** | 一張訂單最多一筆 |
| amount | INTEGER | ✓ | — | CHECK：≥ 0 | 付款金額（新台幣整數） |
| status | TEXT | ✓ | — | CHECK：success、failed | 模擬付款成功或失敗（沒有任何真實扣款） |
| created_at | REAL | ✓ | — | — | 付款時間（Unix 秒） |

### 3.14 tickets（模擬票券）

| 欄位 | 型別 | 必填 | 預設 | 鍵／約束 | 說明 |
| --- | --- | --- | --- | --- | --- |
| id | INTEGER | — | — | 主鍵（自動遞增） | 票券編號 |
| item_id | INTEGER | ✓ | — | 外鍵 → order_items.id；**唯一** | 一座一票 |
| token | TEXT | ✓ | — | **唯一** | 票碼（32 個字元的隨機字串；等同票券的「密碼」，不要貼到公開處） |
| issued_at | REAL | ✓ | — | — | 出票時間（Unix 秒） |
| redeemed_at | REAL | — | — | 與 redeemed_by 須同時為空或同時有值 | 核銷時間；為空代表尚未核銷 |
| redeemed_by | INTEGER | — | — | 外鍵 → users.id | 核銷的管理員 |

### 3.15 import_logs（匯入紀錄）

| 欄位 | 型別 | 必填 | 預設 | 鍵／約束 | 說明 |
| --- | --- | --- | --- | --- | --- |
| id | INTEGER | — | — | 主鍵（自動遞增） | 紀錄編號 |
| user_id | INTEGER | — | — | 外鍵 → users.id | 執行匯入的管理員；為空代表系統（首次啟動自動匯入） |
| created_at | REAL | ✓ | — | — | 匯入時間（Unix 秒） |
| digest | TEXT | ✓ | — | — | 當次 `data/catalog.json` 的 SHA-256；失敗時為空字串 |
| status | TEXT | ✓ | — | — | success 或 failed |
| detail | TEXT | ✓ | — | — | 成功時是各表新增筆數（JSON）；失敗時是錯誤代碼（例如 invalid_catalog） |

### 3.16 audit_logs（稽核紀錄）

| 欄位 | 型別 | 必填 | 預設 | 鍵／約束 | 說明 |
| --- | --- | --- | --- | --- | --- |
| id | INTEGER | — | — | 主鍵（自動遞增） | 紀錄編號 |
| user_id | INTEGER | — | — | 外鍵 → users.id | 操作者；為空代表系統 |
| created_at | REAL | ✓ | — | — | 時間（Unix 秒） |
| action | TEXT | ✓ | — | — | 動作代碼，見下 |
| detail | TEXT | ✓ | — | — | 補充說明（例如 order=1）；不含密碼與票碼 |

動作代碼：`bootstrap`（首次啟動匯入）、`auth.create`／`auth.login`／`auth.logout`、`order.held`／`order.paid`／`order.failed`／`order.cancelled`／`order.expired`、`ticket.redeemed`、`admin.import`（及 `.failed`）、`admin.<表名>.post`／`.patch`／`.delete`（管理頁的資料維護）。

## 4. 索引與觸發器

| 名稱 | 類型 | 所屬表 | 內容與用途 |
| --- | --- | --- | --- |
| session_owner | 索引 | sessions | user_id，查某會員的登入階段 |
| schedule | 索引 | showtimes | starts_at, movie_id, cinema_id，依日期與片查場次 |
| member_history | 索引 | orders | user_id, id，查會員歷史訂單 |
| pending | 索引 | orders | status, expires_at，找逾時的保留單 |
| holder | 索引 | showtime_seats | order_id，由訂單找座位 |
| snapshot_immutable | 觸發器 | seat_snapshots | `BEFORE UPDATE`：拒絕任何更新 |

另有 18 個 `_v1` 觸發器，分組見 [衝突防護](conflict-protection.md)，完整條件見 [結構定義](../backend/schema.sql)。

明示索引共 5 個。SQLite 另建 16 個自動索引，其中 2 個來自 sessions.digest 與 showtime_seats 的主鍵，2 個來自 auditoriums 的 (id, cinema_id) 和 orders 的 (id, showtime_id) 唯一限制。其餘 12 個來自下列唯一限制。users.username、cinemas／auditoriums／movies 的（source, external_id）、showtimes 的（source, cinema_id, external_id）、seats 的（auditorium_id, label）、ticket_prices 的（showtime_id, name）、order_items 的（order_id, seat_id）、payments.order_id、tickets.item_id、tickets.token、seat_snapshots.showtime_id。

## 5. 訂單與座位狀態

```mermaid
stateDiagram-v2
    [*] --> held : 會員確認保留(座位 held，限時 300 秒)
    held --> paid : 模擬付款成功(座位 sold，出票)
    held --> failed : 模擬付款失敗(釋放座位)
    held --> cancelled : 會員取消(釋放座位)
    held --> expired : 滿 300 秒(釋放座位)
    paid --> [*]
    failed --> [*]
    cancelled --> [*]
    expired --> [*]
```

重點規則：

- **同一場次同一座位最多由一筆有效訂單占用**：下單時以條件式更新鎖定座位，同時搶同一個座位只會有一人成功，另一人得到 409。
- **保留 300 秒**：`orders.expires_at = created_at + 300`。系統沒有背景排程，逾時單會在「下一次相關查詢或交易」時才被清理，所以資料庫裡可能暫時看到 `held` 但已過期的單（`queries.sql` Q14 看得到剩餘秒數為負數）。
- **付款失敗或取消後，訂單不能復原**，要重新下單。
- **票價已含加價**：`ticket_prices.amount` 與 `order_items.unit_price` 都是最終單價；`showtimes.surcharge` 只是說明。
- **一座一票**：付款成功才有 `tickets`；核銷只能一次（第二次核銷被拒絕）。
- 訂單、付款、票券都是**模擬**，沒有任何真實金流或入場效力。
- **座位圖的「本人」標記不是資料表欄位**：網頁查座位時，系統比對 `showtime_seats.order_id` 所屬訂單是不是目前登入者的；他人的保留或已售、以及未登入，都只顯示狀態、不標記為本人。

## 6. 欄位格式備忘

| 項目 | 格式 | 例 |
| --- | --- | --- |
| 開演時間（showtimes.starts_at） | ISO 8601 文字，+08:00 | 2026-12-17T19:30:00+08:00 |
| 其他時間（orders、payments、tickets、sessions、日誌） | Unix 秒（REAL，UTC） | 轉台灣時間：`datetime(x,'unixepoch','+8 hours')` |
| 金額 | 整數新台幣 | 300 |
| 座位圖（layout） | JSON：列的陣列，每列是座位標籤陣列，`null` 為走道 | [["F1","F2","F3",null,"F4"]] |
| 外部代號（external_id） | 目錄檔內的字串，模擬資料以 `sim-` 開頭 | sim-15-1-20261217-1930 |

## 7. 本版的已知限制（結構層面）

- 資料庫沒有限制 `seat_status`、`price_status`、`showtimes.version`、`tickets.token` 長度等欄位的內容，這些由匯入程式或應用程式把關。
- `seat_snapshots` 只擋 `UPDATE`；沒有擋 `DELETE`（實際操作請勿手動刪除）。
- `order_items` 與 `showtime_seats` 之間沒有直接的外鍵；兩者的一致性由下單交易維持，可用 `queries.sql` Q19 的 C4、C5 檢查。
- 刪除用的是「軟刪除」：管理頁的刪除是把 `active` 設為 0，不是真的移除列。
- 這是單機 SQLite；同時間的寫入會排隊（交易先取得寫鎖），不適合當作多人線上服務。
- 新寫入由觸發器和交易共同約束。舊資料不會因此修復，排場重疊仍需由後端判斷。詳見 [衝突防護](conflict-protection.md)。
