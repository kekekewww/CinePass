-- CinePass V4.1 Trial1445 | SQLite 3.42+
-- 在 CinePass 目錄用全新記憶體庫執行，不需啟動網站。
-- sqlite3 -init /dev/null -bail :memory: ".read backend/schema.sql" ".read docs/constraint-check.sql"
-- 本檔僅查詢。預期 S01 至 S15 的 observed 和 expected 相同，末欄均為 OK。
-- 這 15 項是結構檢查，與教材的 15 種交易情境 C1 至 C15 分開。
WITH
objects AS (SELECT type, name, tbl_name, sql FROM sqlite_schema),
unique_keys AS (
  SELECT t.name AS tbl, i.name AS idx,
         (SELECT group_concat(name, ',') FROM
             (SELECT name FROM pragma_index_info(i.name) ORDER BY seqno)) AS cols
  FROM objects t JOIN pragma_index_list(t.name) AS i
  WHERE t.type='table' AND i."unique"=1 AND i.partial=0
),
checks(id, item, observed, expected) AS (
  VALUES
  ('S01','業務表',(SELECT count(*) FROM objects WHERE type='table' AND name NOT GLOB 'sqlite_*'),16),
  ('S02','明示索引',(SELECT count(*) FROM objects WHERE type='index' AND sql IS NOT NULL),5),
  ('S03','自動索引',(SELECT count(*) FROM objects WHERE type='index' AND sql IS NULL),16),
  ('S04','外鍵已啟用',(SELECT foreign_keys FROM pragma_foreign_keys),1),
  ('S05','同場同座複合主鍵',(SELECT count(*) FROM pragma_table_info('showtime_seats')
     WHERE (name='showtime_id' AND pk=1) OR (name='seat_id' AND pk=2)),2),
  ('S06','訂單與場次複合外鍵',(SELECT count(*) FROM pragma_foreign_key_list('showtime_seats') a
     JOIN pragma_foreign_key_list('showtime_seats') b ON a.id=b.id
     WHERE a."table"='orders' AND a."from"='order_id' AND a."to"='id'
       AND b."from"='showtime_id' AND b."to"='showtime_id'),1),
  ('S07','同單同座唯一',(SELECT count(*) FROM unique_keys WHERE tbl='order_items' AND cols='order_id,seat_id'),1),
  ('S08','每單至多一筆付款',(SELECT count(*) FROM unique_keys WHERE tbl='payments' AND cols='order_id'),1),
  ('S09','每明細至多一票',(SELECT count(*) FROM unique_keys WHERE tbl='tickets' AND cols='item_id'),1),
  ('S10','票券識別值唯一',(SELECT count(*) FROM unique_keys WHERE tbl='tickets' AND cols='token'),1),
  ('S11','每場至多一份快照',(SELECT count(*) FROM unique_keys WHERE tbl='seat_snapshots' AND cols='showtime_id'),1),
  ('S12','快照更新保護',(SELECT count(*) FROM objects WHERE type='trigger' AND tbl_name='seat_snapshots'
     AND name='snapshot_immutable'),1),
  ('S13','跨表與狀態觸發器',(SELECT count(*) FROM objects WHERE type='trigger' AND name GLOB '*_v1'),18),
  ('S14','外鍵異常列',(SELECT count(*) FROM pragma_foreign_key_check),0),
  ('S15','完整性異常列',(SELECT count(*) FROM pragma_integrity_check WHERE integrity_check<>'ok'),0)
)
SELECT id, item, observed, expected, CASE WHEN observed=expected THEN 'OK' ELSE 'CHECK' END AS result
FROM checks ORDER BY id;

-- C12 示意：以同一影廳、同一天的分鐘數比較半開區間，前場 19:30 開演，片長 112 分鐘。
-- 預期 19:31|重疊、21:22|相接。只示範時段計算，未呼叫後端或新增場次。
WITH next_show(label, start_min) AS (VALUES ('19:31',19*60+31),('21:22',21*60+22))
SELECT label, CASE WHEN start_min<19*60+30+112 THEN '重疊' ELSE '相接' END AS example
FROM next_show ORDER BY start_min;
