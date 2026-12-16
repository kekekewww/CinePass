PRAGMA foreign_keys=ON;
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS users (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 username TEXT NOT NULL UNIQUE COLLATE NOCASE, password_hash TEXT NOT NULL,
 role TEXT NOT NULL DEFAULT 'member' CHECK(role IN ('member','admin')),
 active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)), created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
 digest TEXT PRIMARY KEY NOT NULL, user_id INTEGER NOT NULL REFERENCES users(id),
 expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS session_owner ON sessions(user_id);
CREATE TABLE IF NOT EXISTS cinemas (
 id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
 source TEXT NOT NULL DEFAULT 'simulated', external_id TEXT,
 active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
 UNIQUE(source,external_id)
);
CREATE TABLE IF NOT EXISTS auditoriums (
 id INTEGER PRIMARY KEY AUTOINCREMENT, cinema_id INTEGER NOT NULL REFERENCES cinemas(id),
 name TEXT NOT NULL, layout TEXT NOT NULL,
 source TEXT NOT NULL DEFAULT 'simulated', external_id TEXT,
 active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
 UNIQUE(source,external_id), UNIQUE(id,cinema_id)
);
CREATE TABLE IF NOT EXISTS seats (
 id INTEGER PRIMARY KEY AUTOINCREMENT, auditorium_id INTEGER NOT NULL REFERENCES auditoriums(id),
 label TEXT NOT NULL, UNIQUE(auditorium_id,label)
);
CREATE TABLE IF NOT EXISTS movies (
 id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, duration_minutes INTEGER,
 rating TEXT, synopsis TEXT, poster TEXT,
 source TEXT NOT NULL DEFAULT 'simulated', external_id TEXT,
 active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
 UNIQUE(source,external_id)
);
CREATE TABLE IF NOT EXISTS showtimes (
 id INTEGER PRIMARY KEY AUTOINCREMENT, cinema_id INTEGER NOT NULL REFERENCES cinemas(id),
 auditorium_id INTEGER NOT NULL, movie_id INTEGER NOT NULL REFERENCES movies(id),
 starts_at TEXT NOT NULL, version TEXT NOT NULL, surcharge INTEGER DEFAULT 0 CHECK(surcharge>=0),
 seat_status TEXT NOT NULL DEFAULT 'ok', price_status TEXT NOT NULL DEFAULT 'ok',
 source TEXT NOT NULL DEFAULT 'simulated', external_id TEXT,
 active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
 FOREIGN KEY(auditorium_id,cinema_id) REFERENCES auditoriums(id,cinema_id),
 UNIQUE(source,cinema_id,external_id)
);
CREATE INDEX IF NOT EXISTS schedule ON showtimes(starts_at,movie_id,cinema_id);
CREATE TABLE IF NOT EXISTS ticket_prices (
 id INTEGER PRIMARY KEY AUTOINCREMENT, showtime_id INTEGER NOT NULL REFERENCES showtimes(id),
 name TEXT NOT NULL, amount INTEGER NOT NULL CHECK(typeof(amount)='integer' AND amount>=0),
 active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)), UNIQUE(showtime_id,name)
);
CREATE TABLE IF NOT EXISTS seat_snapshots (
 id INTEGER PRIMARY KEY AUTOINCREMENT, showtime_id INTEGER NOT NULL UNIQUE REFERENCES showtimes(id),
 captured_at TEXT NOT NULL, layout TEXT NOT NULL, unavailable TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS snapshot_immutable BEFORE UPDATE ON seat_snapshots
 BEGIN SELECT RAISE(ABORT,'immutable snapshot'); END;
CREATE TABLE IF NOT EXISTS orders (
 id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id),
 showtime_id INTEGER NOT NULL REFERENCES showtimes(id),
 status TEXT NOT NULL CHECK(status IN ('held','paid','expired','cancelled','failed')),
 total INTEGER NOT NULL CHECK(total>=0), created_at REAL NOT NULL,
 expires_at REAL NOT NULL, updated_at REAL NOT NULL,
 UNIQUE(id,showtime_id)
);
CREATE INDEX IF NOT EXISTS member_history ON orders(user_id,id);
CREATE INDEX IF NOT EXISTS pending ON orders(status,expires_at);
CREATE TABLE IF NOT EXISTS showtime_seats (
 showtime_id INTEGER NOT NULL REFERENCES seat_snapshots(showtime_id),
 seat_id INTEGER NOT NULL REFERENCES seats(id),
 status TEXT NOT NULL CHECK(status IN ('available','unavailable','held','sold')),
 order_id INTEGER, PRIMARY KEY(showtime_id,seat_id),
 FOREIGN KEY(order_id,showtime_id) REFERENCES orders(id,showtime_id),
 CHECK((status IN ('held','sold'))=(order_id IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS holder ON showtime_seats(order_id);
CREATE TABLE IF NOT EXISTS order_items (
 id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER NOT NULL REFERENCES orders(id),
 seat_id INTEGER NOT NULL REFERENCES seats(id), price_id INTEGER NOT NULL REFERENCES ticket_prices(id),
 unit_price INTEGER NOT NULL CHECK(unit_price>=0), price_name TEXT NOT NULL,
 UNIQUE(order_id,seat_id)
);
CREATE TABLE IF NOT EXISTS payments (
 id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER NOT NULL UNIQUE REFERENCES orders(id),
 amount INTEGER NOT NULL CHECK(amount>=0), status TEXT NOT NULL CHECK(status IN ('success','failed')),
 created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tickets (
 id INTEGER PRIMARY KEY AUTOINCREMENT, item_id INTEGER NOT NULL UNIQUE REFERENCES order_items(id),
 token TEXT NOT NULL UNIQUE, issued_at REAL NOT NULL,
 redeemed_at REAL, redeemed_by INTEGER REFERENCES users(id),
 CHECK((redeemed_at IS NULL)=(redeemed_by IS NULL))
);
CREATE TABLE IF NOT EXISTS import_logs (
 id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER REFERENCES users(id),
 created_at REAL NOT NULL, digest TEXT NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_logs (
 id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER REFERENCES users(id),
 created_at REAL NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL
);

-- Cross-table guards. They reject bad writes from any client of this file, and the
-- whole request rolls back. IF NOT EXISTS never replaces an older body, so a changed
-- rule needs a new suffix plus DROP TRIGGER for the old name. Deletes stay open for
-- the demo reset, where foreign keys already force the order of removal.

-- G1, G2: references that later rows rely on never move.
CREATE TRIGGER IF NOT EXISTS price_show_fixed_v1 BEFORE UPDATE ON ticket_prices
WHEN NEW.id IS NOT OLD.id OR NEW.showtime_id IS NOT OLD.showtime_id
BEGIN SELECT RAISE(ABORT,'price_show_fixed'); END;

CREATE TRIGGER IF NOT EXISTS seat_hall_fixed_v1 BEFORE UPDATE ON seats
WHEN NEW.id IS NOT OLD.id OR NEW.auditorium_id IS NOT OLD.auditorium_id OR NEW.label IS NOT OLD.label
BEGIN SELECT RAISE(ABORT,'seat_hall_fixed'); END;

CREATE TRIGGER IF NOT EXISTS show_hall_fixed_v1 BEFORE UPDATE ON showtimes
WHEN (NEW.id IS NOT OLD.id OR NEW.auditorium_id IS NOT OLD.auditorium_id)
 AND EXISTS(SELECT 1 FROM seat_snapshots WHERE showtime_id=OLD.id)
BEGIN SELECT RAISE(ABORT,'show_hall_fixed'); END;

-- REPLACE deletes and reinserts, so UPDATE guards alone cannot pin an existing ID.
CREATE TRIGGER IF NOT EXISTS price_show_fixed_insert_v1 BEFORE INSERT ON ticket_prices
WHEN EXISTS(SELECT 1 FROM ticket_prices WHERE id=NEW.id)
BEGIN SELECT RAISE(ABORT,'price_show_fixed'); END;

CREATE TRIGGER IF NOT EXISTS seat_hall_fixed_insert_v1 BEFORE INSERT ON seats
WHEN EXISTS(SELECT 1 FROM seats WHERE id=NEW.id)
BEGIN SELECT RAISE(ABORT,'seat_hall_fixed'); END;

CREATE TRIGGER IF NOT EXISTS show_hall_fixed_insert_v1 BEFORE INSERT ON showtimes
WHEN EXISTS(SELECT 1 FROM showtimes WHERE id=NEW.id)
BEGIN SELECT RAISE(ABORT,'show_hall_fixed'); END;

-- G2: a screening only offers seats of its own auditorium, and starts unsold.
CREATE TRIGGER IF NOT EXISTS show_seat_insert_v1 BEFORE INSERT ON showtime_seats
BEGIN
 SELECT RAISE(ABORT,'show_seat_hall') WHERE (SELECT auditorium_id FROM seats WHERE id=NEW.seat_id)
  IS NOT (SELECT auditorium_id FROM showtimes WHERE id=NEW.showtime_id);
 SELECT RAISE(ABORT,'show_seat_initial') WHERE NEW.status NOT IN ('available','unavailable')
  OR EXISTS(SELECT 1 FROM showtime_seats WHERE showtime_id=NEW.showtime_id AND seat_id=NEW.seat_id);
END;

-- G3, G4: available -> held -> sold, or held -> available once the order has closed.
CREATE TRIGGER IF NOT EXISTS show_seat_state_v1 BEFORE UPDATE ON showtime_seats
BEGIN
 SELECT RAISE(ABORT,'show_seat_fixed')
  WHERE NEW.showtime_id IS NOT OLD.showtime_id OR NEW.seat_id IS NOT OLD.seat_id;
 SELECT RAISE(ABORT,'show_seat_state') WHERE NOT (
  (NEW.status=OLD.status AND NEW.order_id IS OLD.order_id)
  OR (OLD.status IN ('available','unavailable') AND NEW.status IN ('available','unavailable'))
  OR (OLD.status='available' AND NEW.status='held'
      AND (SELECT status FROM orders WHERE id=NEW.order_id) IS 'held')
  OR (OLD.status='held' AND NEW.status='available'
      AND (SELECT status FROM orders WHERE id=OLD.order_id) IN ('failed','cancelled','expired'))
  OR (OLD.status='held' AND NEW.status='sold' AND NEW.order_id IS OLD.order_id
      AND (SELECT status FROM orders WHERE id=NEW.order_id) IS 'paid'
      AND EXISTS(SELECT 1 FROM order_items WHERE order_id=NEW.order_id AND seat_id=NEW.seat_id)));
END;

-- G4: an order starts held, keeps its terms, and closes exactly once.
CREATE TRIGGER IF NOT EXISTS order_insert_v1 BEFORE INSERT ON orders
WHEN NEW.status<>'held' OR typeof(NEW.total)<>'integer' OR EXISTS(SELECT 1 FROM orders WHERE id=NEW.id)
BEGIN SELECT RAISE(ABORT,'order_initial'); END;

CREATE TRIGGER IF NOT EXISTS order_fixed_v1
BEFORE UPDATE ON orders
WHEN NEW.id IS NOT OLD.id OR NEW.user_id IS NOT OLD.user_id OR NEW.showtime_id IS NOT OLD.showtime_id
 OR NEW.total IS NOT OLD.total OR NEW.created_at IS NOT OLD.created_at
 OR NEW.expires_at IS NOT OLD.expires_at
BEGIN SELECT RAISE(ABORT,'order_fixed'); END;

CREATE TRIGGER IF NOT EXISTS order_state_v1 BEFORE UPDATE OF status ON orders
WHEN NEW.status IS NOT OLD.status
BEGIN
 SELECT RAISE(ABORT,'order_state') WHERE OLD.status<>'held' OR NEW.status NOT IN ('paid','failed','cancelled','expired');
 -- failed needs a failed payment, cancelled and expired need no payment at all.
 SELECT RAISE(ABORT,'order_payment') WHERE (SELECT status FROM payments WHERE order_id=OLD.id AND amount=OLD.total)
  IS NOT CASE NEW.status WHEN 'paid' THEN 'success' WHEN 'failed' THEN 'failed' END;
END;

CREATE TRIGGER IF NOT EXISTS order_paid_v1 BEFORE UPDATE OF status ON orders
WHEN OLD.status='held' AND NEW.status='paid'
BEGIN
 -- sum() is NULL without items, so an empty order can never be paid.
 SELECT RAISE(ABORT,'order_total')
  WHERE (SELECT sum(unit_price) FROM order_items WHERE order_id=OLD.id) IS NOT OLD.total;
 SELECT RAISE(ABORT,'item_price') WHERE EXISTS(
  SELECT 1 FROM order_items i LEFT JOIN ticket_prices p ON p.id=i.price_id
  WHERE i.order_id=OLD.id AND p.showtime_id IS NOT OLD.showtime_id);
 SELECT RAISE(ABORT,'order_seats') WHERE EXISTS(
   SELECT 1 FROM order_items i WHERE i.order_id=OLD.id AND NOT EXISTS(
    SELECT 1 FROM showtime_seats ss WHERE ss.showtime_id=OLD.showtime_id
     AND ss.seat_id=i.seat_id AND ss.order_id=OLD.id AND ss.status='held'))
  OR (SELECT count(*) FROM showtime_seats WHERE order_id=OLD.id)
   <> (SELECT count(*) FROM order_items WHERE order_id=OLD.id);
END;

-- G1, G3: an item quotes its own screening's price for a seat its order holds.
CREATE TRIGGER IF NOT EXISTS item_insert_v1 BEFORE INSERT ON order_items
BEGIN
 SELECT RAISE(ABORT,'item_price') WHERE NOT EXISTS(
  SELECT 1 FROM orders o JOIN ticket_prices p ON p.showtime_id=o.showtime_id
  WHERE o.id=NEW.order_id AND o.status='held' AND p.id=NEW.price_id
   AND p.amount=NEW.unit_price AND p.name=NEW.price_name);
 SELECT RAISE(ABORT,'item_seat') WHERE NOT EXISTS(
  SELECT 1 FROM orders o JOIN showtime_seats ss ON ss.showtime_id=o.showtime_id AND ss.order_id=o.id
  WHERE o.id=NEW.order_id AND ss.seat_id=NEW.seat_id AND ss.status='held');
 SELECT RAISE(ABORT,'item_fixed') WHERE EXISTS(SELECT 1 FROM order_items
  WHERE id=NEW.id OR (order_id=NEW.order_id AND seat_id=NEW.seat_id));
END;

CREATE TRIGGER IF NOT EXISTS item_fixed_v1 BEFORE UPDATE ON order_items
BEGIN SELECT RAISE(ABORT,'item_fixed'); END;

-- One payment, for the full total, while the order is still held.
CREATE TRIGGER IF NOT EXISTS payment_insert_v1 BEFORE INSERT ON payments
WHEN NOT EXISTS(SELECT 1 FROM orders WHERE id=NEW.order_id AND status='held' AND total=NEW.amount)
 OR EXISTS(SELECT 1 FROM payments WHERE id=NEW.id OR order_id=NEW.order_id)
BEGIN SELECT RAISE(ABORT,'payment_order'); END;

CREATE TRIGGER IF NOT EXISTS payment_fixed_v1 BEFORE UPDATE ON payments
BEGIN SELECT RAISE(ABORT,'payment_fixed'); END;

-- A ticket needs a paid order and a sold seat. It is redeemed once and never reissued.
CREATE TRIGGER IF NOT EXISTS ticket_insert_v1 BEFORE INSERT ON tickets
WHEN NEW.redeemed_at IS NOT NULL
 OR NOT EXISTS(SELECT 1 FROM order_items i JOIN orders o ON o.id=i.order_id
  JOIN showtime_seats ss ON ss.showtime_id=o.showtime_id AND ss.seat_id=i.seat_id AND ss.order_id=o.id
  WHERE i.id=NEW.item_id AND o.status='paid' AND ss.status='sold')
 OR EXISTS(SELECT 1 FROM tickets WHERE id=NEW.id OR item_id=NEW.item_id OR token=NEW.token)
BEGIN SELECT RAISE(ABORT,'ticket_order'); END;

CREATE TRIGGER IF NOT EXISTS ticket_fixed_v1 BEFORE UPDATE ON tickets
WHEN OLD.redeemed_at IS NOT NULL OR NEW.id IS NOT OLD.id OR NEW.item_id IS NOT OLD.item_id
 OR NEW.token IS NOT OLD.token OR NEW.issued_at IS NOT OLD.issued_at
BEGIN SELECT RAISE(ABORT,'ticket_fixed'); END;
COMMIT;
