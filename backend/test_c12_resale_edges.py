"""C12 supplement. Run python -B -m unittest -v backend.test_c12_resale_edges."""
import unittest
from datetime import datetime, timedelta

from . import test_backend


class ResaleEdges(unittest.TestCase):
    def setUp(self):
        self.addCleanup(self.check_cleanup)
        test_backend.CinePass.setUp(self)

    def check_cleanup(self):
        if hasattr(self, "base"):
            self.assertFalse(self.base.exists())
            self.evidence(fixture_removed=True)

    tearDown = test_backend.CinePass.tearDown
    api = test_backend.CinePass.api
    rows = test_backend.CinePass.rows
    reserve = test_backend.CinePass.reserve
    state = test_backend.CinePass.state
    evidence = test_backend.CinePass.evidence

    def show_at(self, sid, timestamp):
        path = "/showtimes?date=" + timestamp[:10]
        shows = self.api(self.b, "GET", path)["showtimes"]
        show = next(s for s in shows if s["id"] == sid)
        self.assertEqual(show["starts_at"], timestamp)
        self.assertEqual(show["auditorium_id"], self.show["auditorium_id"])
        return show

    def issue(self, client, oid):
        paid = self.api(client, "POST", f"/orders/{oid}/pay", success=True)["order"]
        self.assertEqual(paid["status"], "paid")
        self.assertTrue(paid["items"][0]["ticket"]["token"])
        return paid

    def counts(self):
        return self.rows("""SELECT (SELECT count(*) FROM payments WHERE status='success'),
                            (SELECT count(*) FROM tickets)""")[0]

    def check_sql(self, stage, duration, counts, overlap):
        shows = self.rows("""SELECT s.id,s.starts_at,m.duration_minutes,
                             (SELECT count(*) FROM orders o WHERE o.showtime_id=s.id)
                             FROM showtimes s JOIN movies m ON m.id=s.movie_id
                             WHERE s.id IN (6,5) ORDER BY s.id DESC""")
        self.assertEqual([s[2] for s in shows], duration)
        if overlap:
            self.assertEqual(shows[1][3], 0)
        audit = test_backend.audit_database(self.rows)
        self.assertEqual(audit, [("hall_overlap", 5, 6)] if overlap else [])
        self.assertEqual(self.counts(), counts)
        self.assertEqual(self.rows("PRAGMA foreign_key_check"), [])
        self.assertEqual(self.rows("PRAGMA integrity_check"), [("ok",)])
        order = self.api(self.a, "GET", f"/orders/{self.original['id']}")["order"]
        self.assertTrue(order == self.original, "Original order or ticket changed")
        self.evidence(stage=stage, schedule_minutes_order_count=shows, original_unchanged=True,
                      success_and_tickets=counts, audit=audit, fk=0, integrity="ok",
                      ledger=self.rows("""SELECT o.showtime_id,s.label,o.status,o.total,p.status,t.id
                          FROM orders o JOIN order_items i ON i.order_id=o.id
                          JOIN seats s ON s.id=i.seat_id LEFT JOIN payments p ON p.order_id=o.id
                          LEFT JOIN tickets t ON t.item_id=i.id ORDER BY o.id"""))

    def stopped(self, pair, held, stage, durations):
        before = self.state()
        for sid, timestamp in pair:
            show = self.show_at(sid, timestamp)
            self.assertFalse(show["bookable"])
            self.assertEqual(self.rows("""SELECT status FROM showtime_seats
                WHERE showtime_id=? AND seat_id=?""", sid, self.seats["F6"]), [("available",)])
            seats = self.api(self.b, "GET", f"/showtimes/{sid}/seats", 409)
            reserve = self.api(self.b, "POST", "/orders", 409, showtime_id=sid,
                               items=[dict(seat_id=self.seats["F6"], price_id=show["prices"][0]["id"])])
            for rejection in (seats, reserve):
                self.assertEqual(rejection["error"]["code"], "showtime_conflict")
        error = self.api(self.b, "POST", f"/orders/{held}/pay", 409, success=True)["error"]
        self.assertEqual(error["code"], "showtime_conflict")
        self.assertEqual(self.api(self.b, "GET", f"/orders/{held}")["order"]["status"], "held")
        other = self.show_at(self.other["id"], self.other["starts_at"])
        self.assertTrue(other["bookable"])
        self.api(self.b, "GET", f"/showtimes/{other['id']}/seats")
        self.assertEqual(self.state(), before)
        self.evidence(stage=stage, bookable=[False, False], seat_http=[409, 409],
                      reserve_http=[409, 409], held_pay_http=409, reason=error["code"],
                      unrelated_bookable=True, unchanged_tables=sorted(before))
        self.check_sql(stage, durations, (1, 1), True)

    def exercise(self, midnight):
        self.assertEqual(self.sid, 6)
        first = self.show["starts_at"]
        self.assertEqual(first, "2026-12-17T19:30:00+08:00")
        movie = self.api(self.staff, "POST", "/admin/movies", 201,
                         title="待確認片長", duration_minutes=240 if midnight else 100)["item"]["id"]
        if midnight:
            first = "2026-12-17T22:00:00+08:00"
            self.api(self.staff, "PATCH", "/admin/showtimes/6", starts_at=first, movie_id=movie)
            clash = "2026-12-18T01:59:59.999999+08:00"
            fixed = "2026-12-18T02:00:00+08:00"
            minutes, before = 240, [None, 98]
        else:
            self.api(self.staff, "PATCH", "/admin/showtimes/5", movie_id=movie)
            clash = "2026-12-17T19:40:00+08:00"
            fixed = "2026-12-17T21:22:00+08:00"
            minutes, before = 100, [112, None]
        front = self.show_at(6, first)
        self.original = self.issue(self.a, self.reserve(self.a, "F8", show=front)["id"])
        held = self.reserve(self.b, "F7", show=front)["id"]
        # Simulate legacy data only in the fresh fixture. Never move a sold or held show.
        self.assertEqual(self.rows("SELECT count(*) FROM orders WHERE showtime_id=5"), [(0,)])
        self.sql.execute("UPDATE movies SET duration_minutes=NULL WHERE id=?", (movie,))
        self.sql.execute("UPDATE showtimes SET starts_at=? WHERE id=5", (clash,))
        pair = [(6, first), (5, clash)]
        self.stopped(pair, held, "missing", before)
        ledger = self.state()
        self.api(self.staff, "PATCH", f"/admin/movies/{movie}", duration_minutes=minutes)
        self.assertEqual(self.state(), ledger)
        after = [minutes if n is None else n for n in before]
        end = datetime.fromisoformat(first) + timedelta(minutes=after[0])
        self.assertEqual(end, datetime.fromisoformat(fixed))
        delta = end - datetime.fromisoformat(clash)
        self.assertEqual(delta, timedelta(microseconds=1) if midnight else timedelta(minutes=102))
        self.evidence(fill_http=200, end_minus_second_start=str(delta))
        self.stopped(pair, held, "saved_but_blocked", after)
        self.issue(self.b, self.reserve(self.b, "F6", show=self.other)["id"])
        self.assertEqual(self.rows("SELECT count(*) FROM orders WHERE showtime_id=5"), [(0,)])
        self.api(self.staff, "PATCH", "/admin/showtimes/5", starts_at=fixed)
        self.check_sql("touching", after, (2, 2), False)
        for sid, timestamp in [(6, first), (5, fixed)]:
            show = self.show_at(sid, timestamp)
            self.assertTrue(show["bookable"])
            self.api(self.b, "GET", f"/showtimes/{sid}/seats")
            self.issue(self.b, self.reserve(self.b, "F6", show=show)["id"])
        self.issue(self.b, held)
        self.evidence(reschedule_http=200, bookable=[True, True], reserve_http=[201, 201],
                      pay_http=[200, 200], previous_hold_paid=200, unrelated_paid=200)
        self.check_sql("sold_after_repair", after, (5, 5), False)

    def test_midnight_one_microsecond(self):
        self.exercise(midnight=True)

    def test_1940_contained_in_1930(self):
        self.exercise(midnight=False)

