-- CinePass V4.1 可攜包：唯讀範例查詢（ZIP 內路徑 docs/queries.sql）
--
-- 全部是 SELECT 與唯讀 PRAGMA，不會改動資料庫。所有資料皆為「模擬」。
-- 執行（在 解壓目錄，先設定 CINEPASS_DB；兩種擇一）：
--   A. sqlite3 命令列：  sqlite3 -readonly -header -column "$CINEPASS_DB" < docs/queries.sql
--   B. 只有 Python 時：  見 docs/erd-data-dictionary.md「§0 怎麼執行本檔」的小程式
-- 建議在伺服器停止或閒置時查詢；伺服器運作中也可讀，但看到的是當下瞬間的資料。
--
-- 時間欄位說明：orders / payments / tickets / sessions / audit_logs 等的時間是 Unix 秒數（REAL），
-- 下列查詢以 datetime(x,'unixepoch','+8 hours') 轉成台灣時間。showtimes.starts_at 是文字，
-- 已是 +08:00 的 ISO 8601。
--
-- 預期值標示：「全新匯入」＝尚未有任何會員下單的資料庫；其餘結果依你的操作而定。
-- 本檔沒有任何帳號密碼、密碼雜湊、session 或完整票碼的查詢。


-- ==================== Q01 各表筆數 ====================
-- 全新匯入預期：cinemas 2、auditoriums 2、seats 160、movies 2、showtimes 42、ticket_prices 126、
-- seat_snapshots 42、showtime_seats 3360、users 0（建立管理員後為 1）、orders 0，首次成功匯入會留下 import_logs 與 audit_logs。
SELECT 'users' AS tbl, COUNT(*) AS n FROM users
UNION ALL SELECT 'sessions', COUNT(*) FROM sessions
UNION ALL SELECT 'cinemas', COUNT(*) FROM cinemas
UNION ALL SELECT 'auditoriums', COUNT(*) FROM auditoriums
UNION ALL SELECT 'seats', COUNT(*) FROM seats
UNION ALL SELECT 'movies', COUNT(*) FROM movies
UNION ALL SELECT 'showtimes', COUNT(*) FROM showtimes
UNION ALL SELECT 'ticket_prices', COUNT(*) FROM ticket_prices
UNION ALL SELECT 'seat_snapshots', COUNT(*) FROM seat_snapshots
UNION ALL SELECT 'showtime_seats', COUNT(*) FROM showtime_seats
UNION ALL SELECT 'orders', COUNT(*) FROM orders
UNION ALL SELECT 'order_items', COUNT(*) FROM order_items
UNION ALL SELECT 'payments', COUNT(*) FROM payments
UNION ALL SELECT 'tickets', COUNT(*) FROM tickets
UNION ALL SELECT 'import_logs', COUNT(*) FROM import_logs
UNION ALL SELECT 'audit_logs', COUNT(*) FROM audit_logs;


-- ==================== Q02 資料來源核對 ====================
-- 預期：四張表的 source 只有 'simulated'，筆數依序 2、2、2、42。
-- 若出現其他值，代表資料庫不是用本包的 data/catalog.json 建立的，請先查明來源。
SELECT 'cinemas' AS tbl, source, COUNT(*) AS n FROM cinemas GROUP BY source
UNION ALL SELECT 'auditoriums', source, COUNT(*) FROM auditoriums GROUP BY source
UNION ALL SELECT 'movies', source, COUNT(*) FROM movies GROUP BY source
UNION ALL SELECT 'showtimes', source, COUNT(*) FROM showtimes GROUP BY source;


-- ==================== Q03 匯入紀錄 ====================
-- 全新庫第一次啟動會自動匯入一次（status=success）。digest 是 data/catalog.json 的 SHA-256。
-- detail 是該次新增的各表筆數（JSON）。user_id 為空代表系統啟動時自動匯入。
SELECT id, user_id, datetime(created_at,'unixepoch','+8 hours') AS created_tw,
       status, digest, detail
FROM import_logs ORDER BY id;


-- ==================== Q04 場次總覽（42 場，全為模擬） ====================
-- 預期：2 間影城 × 7 天（2026-12-16 至 2026-12-22）共 42 列；每列的 source 皆為 simulated。
SELECT s.id AS showtime_id, s.external_id, substr(s.starts_at,1,10) AS day,
       substr(s.starts_at,12,5) AS time, c.name AS cinema, a.name AS auditorium,
       m.title, s.version, s.surcharge, s.seat_status, s.price_status, s.source
FROM showtimes s
JOIN cinemas c ON c.id = s.cinema_id
JOIN auditoriums a ON a.id = s.auditorium_id
JOIN movies m ON m.id = s.movie_id
ORDER BY s.starts_at, s.cinema_id;


-- ==================== Q05 每日、每館場次數 ====================
SELECT substr(s.starts_at,1,10) AS day, c.name AS cinema, COUNT(*) AS shows
FROM showtimes s JOIN cinemas c ON c.id = s.cinema_id
GROUP BY day, s.cinema_id ORDER BY day, s.cinema_id;


-- ==================== Q06 目標場次的票價 ====================
-- 目標場次：台南大遠百威秀、逆光航線、2026-12-17 19:30（外部代號 sim-15-1-20261217-1930）。
-- 預期（全新匯入）：adult 300、student 270、senior 150；amount 已含加價，不要再加一次。
SELECT s.id AS showtime_id, p.id AS price_id, p.name, p.amount, s.surcharge
FROM ticket_prices p JOIN showtimes s ON s.id = p.showtime_id
WHERE s.external_id = 'sim-15-1-20261217-1930'
ORDER BY p.id;


-- ==================== Q07 所有場次的票價範圍與加價 ====================
-- 預期：2D 場 surcharge=0；3D 場 surcharge=40（加價已含在 amount 內）。
SELECT s.version, s.surcharge, COUNT(DISTINCT s.id) AS shows,
       MIN(p.amount) AS min_amount, MAX(p.amount) AS max_amount
FROM showtimes s JOIN ticket_prices p ON p.showtime_id = s.id
GROUP BY s.version, s.surcharge ORDER BY s.version;


-- ==================== Q08 各場次的座位狀態分佈 ====================
-- 全新匯入預期：每場 80 個座位；28 場 2D 為 available 77／unavailable 3，
-- 14 場 3D 為 available 78／unavailable 2（共 112 個初始不可選座位）。
-- 之後 held（保留中）、sold（已售）會隨下單與付款變動。
SELECT s.id AS showtime_id, s.external_id,
       SUM(ss.status = 'available')   AS available,
       SUM(ss.status = 'unavailable') AS unavailable,
       SUM(ss.status = 'held')        AS held,
       SUM(ss.status = 'sold')        AS sold,
       COUNT(*)                       AS total
FROM showtimes s JOIN showtime_seats ss ON ss.showtime_id = s.id
GROUP BY s.id ORDER BY s.id;


-- ==================== Q09 初始不可選座位（來自快照） ====================
-- seat_snapshots 是每場「第一次成功的座位圖」，建立後不可更新。
-- 預期：2D 場為 B2,C3,D8；3D 場為 A3,F5。
SELECT s.id AS showtime_id, s.version, sn.captured_at, sn.unavailable
FROM seat_snapshots sn JOIN showtimes s ON s.id = sn.showtime_id
ORDER BY s.id;


-- ==================== Q10 目標場次 F5、F6、F8 的目前狀態 ====================
-- 全新匯入預期：三格皆 available、order_id 為空。
-- 彩排後：F8 的狀態隨單張訂單變動；F5、F6 隨另一張雙座位訂單變動（見 docs/rehearsal.md）。
SELECT se.label, ss.status, ss.order_id, o.status AS order_status
FROM showtime_seats ss
JOIN seats se ON se.id = ss.seat_id
JOIN showtimes s ON s.id = ss.showtime_id
LEFT JOIN orders o ON o.id = ss.order_id
WHERE s.external_id = 'sim-15-1-20261217-1930' AND se.label IN ('F5','F6','F8')
ORDER BY se.label;


-- ==================== Q11 會員清單（不含密碼雜湊） ====================
SELECT id, username, role, active, datetime(created_at,'unixepoch','+8 hours') AS created_tw
FROM users ORDER BY id;


-- ==================== Q12 訂單明細（含座位、票種、單價） ====================
-- 每個座位一列。單價是下單當下的快照（unit_price、price_name），之後改票價不影響舊單。
SELECT o.id AS order_id, u.username, o.status, o.total,
       datetime(o.created_at,'unixepoch','+8 hours') AS created_tw,
       datetime(o.expires_at,'unixepoch','+8 hours') AS expires_tw,
       s.id AS showtime_id, s.external_id AS show_code, se.label AS seat, oi.price_name, oi.unit_price
FROM orders o
JOIN users u ON u.id = o.user_id
JOIN showtimes s ON s.id = o.showtime_id
JOIN order_items oi ON oi.order_id = o.id
JOIN seats se ON se.id = oi.seat_id
ORDER BY o.id, se.label;


-- ==================== Q13 訂單狀態彙總 ====================
-- 狀態：held 保留中、paid 已付款、expired 逾時、cancelled 已取消、failed 付款失敗。
SELECT status, COUNT(*) AS orders, COALESCE(SUM(total),0) AS total_amount
FROM orders GROUP BY status ORDER BY status;


-- ==================== Q14 保留中的訂單與剩餘秒數 ====================
-- 保留時限為建立後 300 秒。系統沒有背景排程：逾時的單在「下一次相關交易」時才被清理，
-- 所以 remaining_sec 為負數且仍是 held，代表尚未被清理（正常現象，不是錯誤）。
SELECT o.id AS order_id, u.username, o.total,
       datetime(o.expires_at,'unixepoch','+8 hours') AS expires_tw,
       ROUND(o.expires_at - (julianday('now')-2440587.5)*86400, 3) AS remaining_sec
FROM orders o JOIN users u ON u.id = o.user_id
WHERE o.status = 'held' ORDER BY o.expires_at;


-- ==================== Q15 付款紀錄（模擬付款） ====================
-- 每張訂單最多一筆付款（order_id 唯一）。status：success、failed。
SELECT p.id, p.order_id, p.amount, p.status,
       datetime(p.created_at,'unixepoch','+8 hours') AS paid_tw
FROM payments p ORDER BY p.id;


-- ==================== Q16 票券與核銷狀態（不列票碼） ====================
SELECT t.id AS ticket_id, o.id AS order_id, se.label AS seat, 
       datetime(t.issued_at,'unixepoch','+8 hours') AS issued_tw,
       CASE WHEN t.redeemed_at IS NULL THEN '未核銷'
            ELSE datetime(t.redeemed_at,'unixepoch','+8 hours') END AS redeemed_tw,
       ru.username AS redeemed_by
FROM tickets t
JOIN order_items oi ON oi.id = t.item_id
JOIN orders o ON o.id = oi.order_id
JOIN seats se ON se.id = oi.seat_id
LEFT JOIN users ru ON ru.id = t.redeemed_by
ORDER BY t.id;


-- ==================== Q17 營收與票券彙總 ====================
-- paid_revenue 是已付款訂單 total 的合計；應等於 payments 中 success 的 amount 合計。
SELECT (SELECT COALESCE(SUM(total),0) FROM orders WHERE status='paid')          AS paid_revenue,
       (SELECT COALESCE(SUM(amount),0) FROM payments WHERE status='success')    AS payments_success,
       (SELECT COUNT(*) FROM tickets)                                           AS tickets,
       (SELECT COUNT(*) FROM tickets WHERE redeemed_at IS NOT NULL)             AS redeemed;


-- ==================== Q18 會員歷史（每位會員的訂單與座位） ====================
SELECT u.username, o.id AS order_id, o.status, o.total, s.starts_at,
       group_concat(se.label, ',') AS seats
FROM orders o
JOIN users u ON u.id = o.user_id
JOIN showtimes s ON s.id = o.showtime_id
JOIN order_items oi ON oi.order_id = o.id
JOIN seats se ON se.id = oi.seat_id
GROUP BY o.id ORDER BY u.username, o.id;


-- ==================== Q19 一致性檢查（每一項預期 0 列） ====================
-- C1 訂單 total 與明細 unit_price 合計不符
SELECT 'C1 total 與明細不符' AS check_name, o.id AS order_id, o.total, SUM(oi.unit_price) AS items_sum
FROM orders o JOIN order_items oi ON oi.order_id = o.id
GROUP BY o.id HAVING o.total <> SUM(oi.unit_price);

-- C2 已付款訂單沒有成功的付款紀錄
SELECT 'C2 paid 無 success 付款' AS check_name, o.id AS order_id
FROM orders o LEFT JOIN payments p ON p.order_id = o.id AND p.status = 'success'
WHERE o.status = 'paid' AND p.id IS NULL;

-- C3 已付款訂單的座位沒有票券，或未付款訂單卻有票券
SELECT 'C3 票券與付款狀態不符' AS check_name, oi.id AS item_id, o.id AS order_id, o.status
FROM order_items oi JOIN orders o ON o.id = oi.order_id LEFT JOIN tickets t ON t.item_id = oi.id
WHERE (o.status = 'paid' AND t.id IS NULL) OR (o.status <> 'paid' AND t.id IS NOT NULL);

-- C4 座位狀態與訂單狀態不一致（held 座位的訂單須為 held；sold 座位的訂單須為 paid）
SELECT 'C4 座位與訂單狀態不一致' AS check_name, ss.showtime_id, ss.seat_id, ss.status, o.status AS order_status
FROM showtime_seats ss JOIN orders o ON o.id = ss.order_id
WHERE (ss.status = 'held' AND o.status <> 'held') OR (ss.status = 'sold' AND o.status <> 'paid');

-- C5 已付款訂單的座位沒有標為 sold，或 held 訂單的座位沒有標為 held
SELECT 'C5 訂單座位未被占用' AS check_name, o.id AS order_id, o.status, se.label
FROM orders o JOIN order_items oi ON oi.order_id = o.id JOIN seats se ON se.id = oi.seat_id
LEFT JOIN showtime_seats ss ON ss.showtime_id = o.showtime_id AND ss.seat_id = oi.seat_id AND ss.order_id = o.id
WHERE (o.status = 'paid' AND COALESCE(ss.status,'') <> 'sold')
   OR (o.status = 'held'  AND COALESCE(ss.status,'') <> 'held');

-- C6 同一場次、同一座位被兩張有效（held 或 paid）訂單占用
SELECT 'C6 座位重複占用' AS check_name, o.showtime_id, oi.seat_id, COUNT(*) AS orders
FROM order_items oi JOIN orders o ON o.id = oi.order_id
WHERE o.status IN ('held','paid')
GROUP BY o.showtime_id, oi.seat_id HAVING COUNT(*) > 1;

-- C7 快照的初始不可選座位數，與 showtime_seats 中 unavailable 的數量不同
SELECT 'C7 快照與座位表不符' AS check_name, sn.showtime_id,
       json_array_length(sn.unavailable) AS snapshot_unavailable,
       (SELECT COUNT(*) FROM showtime_seats x WHERE x.showtime_id = sn.showtime_id AND x.status = 'unavailable') AS table_unavailable
FROM seat_snapshots sn
WHERE json_array_length(sn.unavailable) <>
      (SELECT COUNT(*) FROM showtime_seats x WHERE x.showtime_id = sn.showtime_id AND x.status = 'unavailable');

-- C8 核銷欄位不成對（有核銷時間卻無核銷者，或相反）。資料表已有 CHECK，正常為 0 列
SELECT 'C8 核銷欄位不成對' AS check_name, id FROM tickets
WHERE (redeemed_at IS NULL) <> (redeemed_by IS NULL);


-- ==================== Q20 資料庫完整性（唯讀 PRAGMA） ====================
-- 預期 integrity_check 回 ok；foreign_key_check 回 0 列。
PRAGMA integrity_check;
PRAGMA foreign_key_check;


-- ==================== Q21 最近的稽核紀錄 ====================
-- detail 可能是匯入筆數或角色代號；本系統不把密碼或票碼寫進稽核。
SELECT a.id, datetime(a.created_at,'unixepoch','+8 hours') AS at_tw,
       COALESCE(u.username,'(系統)') AS actor, a.action, a.detail
FROM audit_logs a LEFT JOIN users u ON u.id = a.user_id
ORDER BY a.id DESC LIMIT 30;
