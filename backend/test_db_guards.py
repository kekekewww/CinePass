"""CP41-DB-B. From the project root: python -B -m unittest -v backend.test_db_guards."""
import sqlite3
import unittest
from collections import Counter

from . import core, test_backend


ITEM = """INSERT INTO order_items(order_id,seat_id,price_id,unit_price,price_name)
          SELECT ?,?,id,amount+?,name||? FROM ticket_prices WHERE id=?"""
SEAT = "UPDATE showtime_seats SET status=?, order_id=? WHERE showtime_id=? AND seat_id=?"
PAY = """INSERT INTO payments(order_id,amount,status,created_at)
         SELECT id,total+?,?,created_at FROM orders WHERE id=?"""
CLOSE = "UPDATE orders SET status=? WHERE id=?"
ISSUE = "INSERT INTO tickets(item_id,token,issued_at) VALUES(?,?,?)"


class DatabaseGuards(unittest.TestCase):
    api = test_backend.CinePass.api
    rows = test_backend.CinePass.rows
    reserve = test_backend.CinePass.reserve
    state = test_backend.CinePass.state
    evidence = test_backend.CinePass.evidence
    tearDown = test_backend.CinePass.tearDown

    def setUp(self):
        test_backend.CinePass.setUp(self)
        self.blocked = Counter()
        self.order = self.reserve(self.a, "F5")["id"]
        self.item = self.rows("SELECT id FROM order_items WHERE order_id=?", self.order)[0][0]
        self.f5, self.f6 = self.seats["F5"], self.seats["F6"]

    def snapshot(self):
        return (self.state(), self.rows("SELECT * FROM seats ORDER BY id"),
                self.rows("SELECT * FROM showtimes ORDER BY id"),
                self.rows("SELECT * FROM audit_logs ORDER BY id"))

    def reject(self, reason, sql, *args, prepare=()):
        """Check statement ABORT first, then the application's transaction rollback."""
        before = self.snapshot()
        with self.app.app_context(), self.assertRaises(sqlite3.IntegrityError) as caught:
            with core.transaction() as (db, now):
                core.audit(db, now, None, "guard.probe", reason)
                for statement, *params in prepare:
                    self.assertEqual(db.execute(statement, params).rowcount, 1)
                with self.assertRaises(sqlite3.IntegrityError, msg=sql) as aborted:
                    db.execute(sql, args)
                self.assertEqual(str(aborted.exception), reason)
                self.assertTrue(db.in_transaction)
                self.assertEqual(db.execute("SELECT changes()").fetchone()[0], 0)
                raise aborted.exception
        self.assertIs(caught.exception, aborted.exception)
        if hasattr(caught.exception, "sqlite_errorname"):
            self.assertEqual(caught.exception.sqlite_errorname, "SQLITE_CONSTRAINT_TRIGGER")
        self.assertEqual(self.snapshot(), before)
        self.blocked[reason] += 1

    def report(self):
        self.evidence(aborts=self.blocked, transactions_rolled_back=sum(self.blocked.values()))

    def test_G1_screening_and_quote(self):
        other = self.other["prices"][0]["id"]
        hold = [(SEAT, "held", self.order, self.sid, self.f6)]
        for price, extra, suffix in ((other, 0, ""), (self.price, 1, ""), (self.price, 0, "!")):
            self.reject("item_price", ITEM, self.order, self.f6, extra, suffix, price, prepare=hold)
        self.reject("item_fixed", "UPDATE order_items SET price_id=? WHERE id=?", other, self.item)
        self.reject("item_fixed", "UPDATE order_items SET unit_price=0 WHERE id=?", self.item)
        self.reject("price_show_fixed", "UPDATE ticket_prices SET showtime_id=? WHERE id=?",
                    self.other["id"], self.price)
        self.reject("price_show_fixed", """INSERT OR REPLACE INTO ticket_prices(id,showtime_id,name,amount)
                    VALUES(?,?,'probe',300)""", self.price, self.other["id"])
        self.report()

    def test_G2_auditorium_and_initial_state(self):
        hall = self.show["auditorium_id"]
        seat, foreign, cinema = self.rows("""SELECT s.id,a.id,a.cinema_id FROM seats s
            JOIN auditoriums a ON a.id=s.auditorium_id WHERE a.id<>? LIMIT 1""", hall)[0]
        self.reject("show_seat_hall", """INSERT INTO showtime_seats VALUES
                    (?,last_insert_rowid(),'available',NULL),(?,?,'available',NULL)""",
                    self.sid, self.sid, seat,
                    prepare=[("INSERT INTO seats(auditorium_id,label) VALUES(?,'probe')", hall)])
        self.reject("show_seat_fixed", "UPDATE showtime_seats SET seat_id=? WHERE showtime_id=? AND seat_id=?",
                    seat, self.sid, self.f5)
        self.reject("show_seat_fixed", """UPDATE showtime_seats SET showtime_id=?
                    WHERE showtime_id=? AND seat_id=?""", self.other["id"], self.sid, self.f6)
        self.reject("seat_hall_fixed", "UPDATE seats SET auditorium_id=? WHERE id=?", foreign, self.f5)
        self.reject("seat_hall_fixed", "UPDATE seats SET label='probe' WHERE id=?", self.f5)
        self.reject("seat_hall_fixed", "INSERT OR REPLACE INTO seats(id,auditorium_id,label) VALUES(?,?,'probe')",
                    self.f5, foreign)
        self.reject("show_hall_fixed", "UPDATE showtimes SET auditorium_id=?,cinema_id=? WHERE id=?",
                    foreign, cinema, self.sid)
        self.reject("show_hall_fixed", """INSERT OR REPLACE INTO showtimes
                    (id,auditorium_id,cinema_id,movie_id,starts_at,version)
                    SELECT id,?,?,movie_id,starts_at,version FROM showtimes WHERE id=?""",
                    foreign, cinema, self.sid)
        for status in ("held", "sold"):
            self.reject("show_seat_initial", "INSERT INTO showtime_seats VALUES(?,last_insert_rowid(),?,?)",
                        self.sid, status, self.order,
                        prepare=[("INSERT INTO seats(auditorium_id,label) VALUES(?,'probe')", hall)])
        self.reject("show_seat_initial", "INSERT OR REPLACE INTO showtime_seats VALUES(?,?,'available',NULL)",
                    self.sid, self.f5)
        self.report()

    def test_G3_only_the_holder_can_claim_a_seat(self):
        second = self.reserve(self.b, "F6")["id"]
        for seat in (self.f6, self.seats["F7"]):
            self.reject("item_seat", ITEM, self.order, seat, 0, "", self.price)
        self.reject("item_fixed", "INSERT OR REPLACE INTO order_items SELECT * FROM order_items WHERE id=?",
                    self.item)
        self.reject("item_fixed", "UPDATE order_items SET seat_id=? WHERE id=?", self.f6, self.item)
        for status, owner in (("available", None), ("held", second), ("sold", self.order)):
            self.reject("show_seat_state", SEAT, status, owner, self.sid, self.f5)
        free = self.seats["F7"]
        self.reject("show_seat_state", SEAT, "sold", self.order, self.sid, free)
        self.reject("show_seat_state", SEAT, "held", self.order, self.sid, free,
                    prepare=[(SEAT, "unavailable", None, self.sid, free)])
        self.api(self.a, "POST", f"/orders/{self.order}/cancel")
        self.reject("show_seat_state", SEAT, "held", self.order, self.sid, self.f5)
        self.report()

    def test_G4_order_and_payment(self):
        oid = self.order
        for status in ("paid", "failed", "cancelled", "expired"):
            self.reject("order_initial", """INSERT INTO orders
                        (user_id,showtime_id,status,total,created_at,expires_at,updated_at)
                        SELECT user_id,showtime_id,?,total,created_at,expires_at,updated_at
                        FROM orders WHERE id=?""", status, oid)
        self.reject("order_initial", """INSERT INTO orders
                    (user_id,showtime_id,status,total,created_at,expires_at,updated_at)
                    SELECT user_id,showtime_id,'held',0.5,created_at,expires_at,updated_at
                    FROM orders WHERE id=?""", oid)
        self.reject("order_initial", "INSERT OR REPLACE INTO orders SELECT * FROM orders WHERE id=?", oid)
        for change in ("total=total+1", "expires_at=expires_at+1", "created_at=created_at+1",
                       "user_id=(SELECT id FROM users WHERE username='bob')", "id=id+100",
                       f"showtime_id={self.other['id']}"):
            self.reject("order_fixed", f"UPDATE orders SET {change} WHERE id=?", oid)
        self.reject("payment_order", PAY, 1, "success", oid)
        success = [(PAY, 0, "success", oid)]
        self.reject("payment_order", PAY, 0, "failed", oid, prepare=success)
        self.reject("payment_fixed", "UPDATE payments SET amount=0 WHERE order_id=?", oid, prepare=success)
        for status in ("paid", "failed"):
            self.reject("order_payment", CLOSE, status, oid)
        for status in ("failed", "cancelled", "expired"):
            self.reject("order_payment", CLOSE, status, oid, prepare=success)
        self.reject("order_payment", CLOSE, "paid", oid, prepare=[(PAY, 0, "failed", oid)])
        # A successful payment alone is insufficient, including for an empty order.
        empty = """INSERT INTO orders(id,user_id,showtime_id,status,total,created_at,expires_at,updated_at)
                   SELECT 100,user_id,showtime_id,'held',0,created_at,expires_at,updated_at
                   FROM orders WHERE id=?"""
        self.reject("order_total", CLOSE, "paid", 100, prepare=[(empty, oid), (PAY, 0, "success", 100)])
        extra = [(SEAT, "held", oid, self.sid, self.f6)]
        self.reject("order_seats", CLOSE, "paid", oid, prepare=success + extra)
        self.reject("order_total", CLOSE, "paid", oid,
                    prepare=success + extra + [(ITEM, oid, self.f6, 0, "", self.price)])
        self.api(self.a, "POST", f"/orders/{oid}/cancel")
        self.reject("payment_order", PAY, 0, "success", oid)
        self.reject("order_state", CLOSE, "held", oid)
        self.report()

    def test_G4_sale_and_redemption(self):
        oid = self.order
        paid = [(PAY, 0, "success", oid), (CLOSE, "paid", oid)]
        sold = paid + [(SEAT, "sold", oid, self.sid, self.f5)]
        for steps in ([], paid):
            self.reject("ticket_order", ISSUE, self.item, "probe", self.now, prepare=steps)
        self.reject("ticket_order", """INSERT INTO tickets(item_id,token,issued_at,redeemed_at,redeemed_by)
                    SELECT ?,'probe',?,?,id FROM users WHERE username='operator'""",
                    self.item, self.now, self.now, prepare=sold)
        issued = sold + [(ISSUE, self.item, "probe", self.now)]
        self.reject("ticket_order", "INSERT OR REPLACE INTO tickets(item_id,token,issued_at) VALUES(?,?,?)",
                    self.item, "again", self.now, prepare=issued)
        self.reject("ticket_fixed", "UPDATE tickets SET token='again' WHERE item_id=?", self.item, prepare=issued)
        redeem = """UPDATE tickets SET redeemed_at=?,redeemed_by=(SELECT id FROM users WHERE username='operator')
                    WHERE item_id=?"""
        self.reject("ticket_fixed", redeem, self.now + 1, self.item,
                    prepare=issued + [(redeem, self.now, self.item)])
        self.reject("order_state", CLOSE, "cancelled", oid, prepare=issued)
        self.reject("show_seat_state", SEAT, "available", None, self.sid, self.f5, prepare=issued)
        self.report()


if __name__ == "__main__":
    unittest.main()
