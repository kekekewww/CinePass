-- Read-only CinePass audit. G1–G5 are followed by separate manual review findings.
-- sqlite3 -readonly "$CINEPASS_DB" < backend/check_consistency.sql

-- G1: an item priced from another screening
SELECT 'item_price' issue, i.id, i.order_id FROM order_items i JOIN orders o ON o.id=i.order_id
JOIN ticket_prices p ON p.id=i.price_id WHERE p.showtime_id<>o.showtime_id;

-- G2: a screening offering a seat of another auditorium
SELECT 'show_seat_hall' issue, ss.showtime_id, ss.seat_id FROM showtime_seats ss
JOIN showtimes s ON s.id=ss.showtime_id JOIN seats k ON k.id=ss.seat_id
WHERE k.auditorium_id<>s.auditorium_id;

-- G3, G4: a held or sold seat without its item, or under an order in another state
SELECT 'seat_order' issue, ss.showtime_id, ss.seat_id FROM showtime_seats ss
LEFT JOIN orders o ON o.id=ss.order_id
LEFT JOIN order_items i ON i.order_id=ss.order_id AND i.seat_id=ss.seat_id
WHERE ss.status IN ('held','sold')
AND (i.id IS NULL OR o.status IS NOT CASE ss.status WHEN 'held' THEN 'held' ELSE 'paid' END);

-- G4: a live or paid order that lost a seat, or a paid order missing a ticket or payment
SELECT 'order_item' issue, o.id, i.seat_id FROM orders o JOIN order_items i ON i.order_id=o.id
LEFT JOIN showtime_seats ss ON ss.showtime_id=o.showtime_id AND ss.seat_id=i.seat_id AND ss.order_id=o.id
LEFT JOIN tickets t ON t.item_id=i.id LEFT JOIN payments p ON p.order_id=o.id AND p.status='success'
WHERE (o.status IN ('held','paid') AND ss.seat_id IS NULL)
OR (o.status='paid') IS NOT (t.id IS NOT NULL) OR (o.status='paid') IS NOT (p.id IS NOT NULL);

SELECT 'payment' issue, o.id, p.id FROM orders o LEFT JOIN payments p ON p.order_id=o.id
WHERE p.status IS NOT CASE o.status WHEN 'paid' THEN 'success' WHEN 'failed' THEN 'failed' END
OR (p.id IS NOT NULL AND p.amount<>o.total);

-- G4: total differs from the items
SELECT 'order_total' issue, o.id, o.total FROM orders o
WHERE o.total IS NOT (SELECT sum(unit_price) FROM order_items WHERE order_id=o.id);

-- G5: two claims on one auditorium. Match core.MISSING_DURATION_MINUTES for a missing running time.
-- Use the wall clock for live holds. Convert canonical ISO timestamps to UTC microseconds.
WITH times AS (
 SELECT s.*,
  CASE WHEN substr(starts_at,20,1)='.'
   THEN unixepoch(substr(starts_at,1,19) || CASE WHEN substr(starts_at,-1)='Z' THEN 'Z'
                                      ELSE substr(starts_at,-6) END) * 1000000
        + CAST(substr(substr(starts_at,21,length(starts_at)-20-
            CASE WHEN substr(starts_at,-1)='Z' THEN 1 ELSE 6 END) || '000000',1,6) AS INTEGER)
   ELSE unixepoch(starts_at)*1000000 END AS instant
 FROM showtimes s
), claims AS (
 SELECT s.id, s.auditorium_id hall, instant start,
  instant+COALESCE(m.duration_minutes,240)*60000000 finish
 FROM times s JOIN movies m ON m.id=s.movie_id WHERE s.active=1
 OR s.id IN (SELECT showtime_id FROM orders WHERE status='paid' OR (status='held' AND expires_at>unixepoch('now','subsec')))
)
SELECT 'hall_overlap' issue, a.id, b.id FROM claims a JOIN claims b ON b.hall=a.hall AND b.id>a.id
WHERE a.start=b.start OR (a.start<b.finish AND b.start<a.finish);

-- G5 manual review
-- 人工待查，保留兩個影廳 ID。即使廳名相同也須人工確認，不可據此合併或改動訂單。
-- 需 SQLite 3.42.0 以上支援 unixepoch('now','subsec')。有效保留依執行當下的系統時鐘判定。
-- 僅處理應用程式的合法 ISO 時間 YYYY-MM-DDTHH:MM:SS[.1至6位數] 加 Z 或 ±HH:MM。
-- 先轉整秒，再加微秒，避免 SQLite 將 .999999 四捨五入。非標準、無時區或無法解析者
-- 列 time_unverified，不以該時間配對。這不是一般日期驗證器，超範圍日期與非法日曆值須另查。
-- duration_missing 含單獨場次。若同列 paid 或 held 非零，未解交易不能按暫估 240 分鐘解除。
-- same_name_overlap 為跨 ID 疑似重疊。unresolved_duration 為暫估結束後仍受未解交易影響的後場
-- （含同 ID）。配對先列較早開演場，時間相同依場次 ID。訂單數不含已到期保留。
WITH
whitespace(chars) AS (
  -- Python str.strip() 的空白字元，包含 Tab、NBSP 及全形空格，不改動內文、大小寫或字形。
  VALUES(char(9,10,11,12,13,28,29,30,31,32,133,160,5760,8192,8193,8194,8195,8196,
              8197,8198,8199,8200,8201,8202,8232,8233,8239,8287,12288))
),
live AS (
  SELECT showtime_id, sum(status='paid') paid, sum(status='held') held
  FROM orders
  WHERE status='paid' OR (status='held' AND expires_at>unixepoch('now','subsec'))
  GROUP BY showtime_id
),
eligible AS (
  SELECT s.id, a.cinema_id, a.id hall, trim(a.name, whitespace.chars) hall_name,
         coalesce(l.paid,0) paid, coalesce(l.held,0) held,
         CASE WHEN typeof(m.duration_minutes)='integer' AND m.duration_minutes>0
              THEN m.duration_minutes END minutes,
         s.starts_at stamp,
         CASE WHEN substr(s.starts_at,-1)='Z' THEN 'Z'
              WHEN substr(s.starts_at,-6) GLOB '[-+][0-9][0-9]:[0-9][0-9]'
              THEN substr(s.starts_at,-6) END zone
  FROM showtimes s JOIN auditoriums a ON a.id=s.auditorium_id
  JOIN movies m ON m.id=s.movie_id CROSS JOIN whitespace
  LEFT JOIN live l ON l.showtime_id=s.id
  WHERE (s.active=1 AND a.active=1) OR l.showtime_id IS NOT NULL
),
parts AS (
  SELECT *, substr(stamp,20,length(stamp)-19-length(zone)) fraction FROM eligible
),
slots AS (
  SELECT *, CASE WHEN substr(stamp,1,19) GLOB
                      '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]'
                  AND (fraction='' OR (length(fraction) BETWEEN 2 AND 7
                       AND substr(fraction,1,1)='.' AND substr(fraction,2) NOT GLOB '*[^0-9]*'))
             THEN unixepoch(substr(stamp,1,19)||zone)*1000000
                + CAST(substr(substr(fraction,2)||'000000',1,6) AS INTEGER) END start_us
  FROM parts
),
findings(issue, first_id, next_id) AS (
  SELECT 'duration_missing', id, NULL FROM slots WHERE minutes IS NULL
  UNION ALL
  SELECT 'time_unverified', id, NULL FROM slots WHERE start_us IS NULL
  UNION ALL
  SELECT CASE WHEN b.start_us < a.start_us + coalesce(a.minutes,240)*60000000
              THEN 'same_name_overlap' ELSE 'unresolved_duration' END, a.id, b.id
  FROM slots a JOIN slots b ON b.cinema_id=a.cinema_id AND b.hall_name=a.hall_name COLLATE BINARY
      AND (b.start_us,b.id)>(a.start_us,a.id)
  WHERE (a.hall<>b.hall AND b.start_us < a.start_us + coalesce(a.minutes,240)*60000000)
     OR (a.minutes IS NULL AND a.paid+a.held>0 AND b.start_us >= a.start_us+240*60000000)
)
SELECT f.issue, a.id showtime_id, b.id other_showtime_id, a.cinema_id,
       a.hall auditorium_id, b.hall other_auditorium_id,
       a.paid, a.held, b.paid other_paid, b.held other_held
FROM findings f JOIN slots a ON a.id=f.first_id LEFT JOIN slots b ON b.id=f.next_id
ORDER BY a.id, b.id, f.issue;
