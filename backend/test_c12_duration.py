"""C12. Run from the project root with python -B -m unittest -v backend.test_c12_duration."""
import unittest

from . import test_backend


def start(clock):
    return f"2026-12-17T{clock}:00+08:00"


class DurationSales(unittest.TestCase):
    api = test_backend.CinePass.api
    rows = test_backend.CinePass.rows
    reserve = test_backend.CinePass.reserve
    evidence = test_backend.CinePass.evidence
    state = test_backend.CinePass.state
    tearDown = test_backend.CinePass.tearDown

    def setUp(self):
        test_backend.CinePass.setUp(self)
        self.assertEqual(self.sid, 6)
        self.assertEqual(self.rows("SELECT duration_minutes FROM movies WHERE id=?",
                                   self.show["movie_id"]), [(112,)])
        self.original = self.reserve(self.a, "F8")["id"]
        paid = self.api(self.a, "POST", f"/orders/{self.original}/pay", success=True)["order"]
        self.ticket = paid["items"][0]["ticket"]
        self.assertTrue(self.ticket["token"])
        self.movie = self.api(self.staff, "POST", "/admin/movies", 201, title="片長待補")["item"]["id"]
        self.checkpoint("original", 1)

    def shows(self):
        rows = self.api(self.b, "GET", "/showtimes?date=2026-12-17")["showtimes"]
        return {row["id"]: row for row in rows}

    def checkpoint(self, stage, expected_paid):
        # Only identifiers and amounts go into evidence. Check the original token in memory.
        original = self.api(self.a, "GET", f"/orders/{self.original}")["order"]
        ticket = original["items"][0]["ticket"]
        self.assertEqual((original["status"], ticket["id"]), ("paid", self.ticket["id"]))
        self.assertTrue(ticket["token"] == self.ticket["token"])
        payments = self.rows("SELECT order_id,amount FROM payments WHERE status='success' ORDER BY id")
        tickets = self.rows("""SELECT i.order_id,o.showtime_id,s.label,i.unit_price,t.id
            FROM tickets t JOIN order_items i ON i.id=t.item_id JOIN orders o ON o.id=i.order_id
            JOIN seats s ON s.id=i.seat_id ORDER BY t.id""")
        self.evidence(stage=stage, payments=payments, tickets=tickets,
                      schedule=self.rows("""SELECT s.id,s.starts_at,m.duration_minutes
                          FROM showtimes s JOIN movies m ON m.id=s.movie_id
                          WHERE s.id IN (5,6) OR s.movie_id=? ORDER BY s.id""", self.movie),
                      orders=self.rows("SELECT id,showtime_id,status,total FROM orders ORDER BY id"),
                      audit=test_backend.audit_database(self.rows),
                      actions=self.rows("SELECT action,count(*) FROM audit_logs GROUP BY action ORDER BY action"))
        self.assertEqual(len(payments), expected_paid)
        self.assertCountEqual(payments, [(row[0], row[3]) for row in tickets])
        self.assertIn((self.original, 6, "F8", 300, self.ticket["id"]), tickets)

    def pending(self):
        entries = self.api(self.staff, "GET", "/admin/stats")["pending_conflicts"]
        self.assertIsInstance(entries, list)
        ids = set()
        for entry in entries:
            self.assertIsInstance(entry["reason"], str)
            self.assertTrue(entry["reason"].strip())
            self.assertIsInstance(entry["showtime_ids"], list)
            ids.update(entry["showtime_ids"])
        self.evidence(pending=[(r["showtime_ids"], r["reason"]) for r in entries])
        return ids

    def blocked(self, sid, held=None):
        before = self.state()
        show = self.shows()[sid]
        self.assertIs(show["bookable"], False)
        # F8 on 6 already belongs to the original buyer. Probe a genuinely available seat.
        seat = self.seats["F6" if sid == 6 else "F8"]
        self.assertEqual(self.rows("SELECT status FROM showtime_seats WHERE showtime_id=? AND seat_id=?",
                                   sid, seat), [("available",)])
        price = self.rows("SELECT id FROM ticket_prices WHERE showtime_id=? AND active ORDER BY id", sid)[0][0]
        errors = {
            "seats": self.api(self.b, "GET", f"/showtimes/{sid}/seats", 409)["error"]["code"],
            "reserve": self.api(self.b, "POST", "/orders", 409, showtime_id=sid,
                                items=[dict(seat_id=seat, price_id=price)])["error"]["code"],
        }
        if held is not None:
            errors["pay"] = self.api(self.b, "POST", f"/orders/{held}/pay", 409, success=True)["error"]["code"]
            self.assertEqual(self.api(self.b, "GET", f"/orders/{held}")["order"]["status"], "held")
        self.evidence(show=sid, bookable=show["bookable"], rejected_409=errors)
        for code in errors.values():
            self.assertIn(code, ("showtime_conflict", "duration_missing"))
        self.assertEqual(self.state(), before)

    def legacy(self, clock):
        # Only the private test database is given a schedule the admin API would reject.
        changed = self.sql.execute("UPDATE showtimes SET movie_id=?,starts_at=? WHERE id=5",
                                   (self.movie, start(clock)))
        self.assertEqual(changed.rowcount, 1)
        self.assertEqual(self.rows("SELECT duration_minutes FROM movies WHERE id=?", self.movie), [(None,)])

    def fill(self, minutes):
        before = self.state()
        self.api(self.staff, "PATCH", f"/admin/movies/{self.movie}", duration_minutes=minutes)
        self.assertEqual(self.rows("SELECT duration_minutes FROM movies WHERE id=?", self.movie), [(minutes,)])
        self.assertEqual(self.state(), before)

    def still_overlapping(self, minutes):
        shows = self.shows()
        holds = {sid: self.reserve(self.b, "F7", show=shows[sid])["id"] for sid in (5, 6)}
        self.legacy("19:31")
        for duration in (None, minutes):
            if duration is not None:
                self.fill(duration)
            self.assertIn(("hall_overlap", 5, 6), test_backend.audit_database(self.rows))
            for sid, oid in holds.items():
                self.blocked(sid, oid)
            self.assertIn(5, self.pending())
            self.checkpoint(f"overlap_{duration}", 1)

    def test_shorter_than_estimate_still_overlaps(self):
        self.still_overlapping(100)

    def test_equal_to_estimate_still_overlaps(self):
        self.still_overlapping(240)

    def reopen(self, sid):
        self.fill(100)
        self.assertFalse({6, sid} & self.pending())
        self.assertEqual(test_backend.audit_database(self.rows), [])
        shows = self.shows()
        for current in (6, sid):
            self.assertIs(shows[current]["bookable"], True)
            self.api(self.b, "GET", f"/showtimes/{current}/seats")
        oid = self.reserve(self.b, "F8", show=shows[sid])["id"]
        self.assertEqual(self.api(self.b, "POST", f"/orders/{oid}/pay", success=True)["order"]["status"], "paid")
        self.assertEqual(self.rows("""SELECT ss.showtime_id,ss.order_id FROM showtime_seats ss
            WHERE seat_id=? AND status='sold' ORDER BY order_id""", self.seats["F8"]),
            [(6, self.original), (sid, oid)])
        self.checkpoint("reopened", 2)

    def test_exactly_touching_after_duration_confirmed(self):
        self.legacy("21:22")
        self.blocked(5)
        self.assertIn(5, self.pending())
        self.checkpoint("touching_missing", 1)
        self.reopen(5)

    def test_new_show_with_price_needs_duration(self):
        fields = dict(cinema_id=self.show["cinema_id"], auditorium_id=self.show["auditorium_id"],
                      movie_id=self.movie, version="2D")
        before = self.state(), self.rows("SELECT * FROM showtimes ORDER BY id")
        error = self.api(self.staff, "POST", "/admin/showtimes", 409, starts_at=start("19:31"), **fields)
        self.assertEqual(error["error"]["code"], "showtime_conflict")
        self.assertEqual((self.state(), self.rows("SELECT * FROM showtimes ORDER BY id")), before)
        self.evidence(rejected_start="19:31", status=409, error=error["error"]["code"], unchanged=True)
        sid = self.api(self.staff, "POST", "/admin/showtimes", 201, starts_at=start("22:00"), **fields)["item"]["id"]
        self.api(self.staff, "POST", "/admin/ticket_prices", 201, showtime_id=sid, name="adult", amount=300)
        self.blocked(sid)
        self.assertIn(sid, self.pending())
        self.assertEqual(self.rows("SELECT duration_minutes FROM movies WHERE id=?", self.movie), [(None,)])
        self.checkpoint("priced_missing", 1)
        self.reopen(sid)

    def test_pending_holds_can_cancel_or_expire(self):
        show = self.shows()[5]
        cancel, expire = (self.reserve(self.b, seat, show=show)["id"] for seat in ("F6", "F7"))
        self.legacy("22:00")
        self.blocked(5, cancel)
        self.assertIn(5, self.pending())
        self.checkpoint("before_release", 1)
        self.assertEqual(self.api(self.b, "POST", f"/orders/{cancel}/cancel")["order"]["status"], "cancelled")
        self.now += 300
        self.assertEqual(self.api(self.b, "GET", f"/orders/{expire}")["order"]["status"], "expired")
        self.assertEqual(self.rows("""SELECT status,order_id FROM showtime_seats
            WHERE showtime_id=5 AND seat_id IN (?,?)""", self.seats["F6"], self.seats["F7"]),
            [("available", None), ("available", None)])
        self.blocked(5)
        self.checkpoint("after_release", 1)


if __name__ == "__main__":
    unittest.main()
