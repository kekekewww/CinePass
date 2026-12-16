"""DB01/C12. Run python -B -m unittest -v backend.test_c12_duplicate_rules."""
import unittest

from . import test_backend


DAY = "2026-12-24"
CONFLICT = "showtime_conflict"


class DuplicateSales(unittest.TestCase):
    api = test_backend.CinePass.api
    rows = test_backend.CinePass.rows
    state = test_backend.CinePass.state
    evidence = test_backend.CinePass.evidence
    tearDown = test_backend.CinePass.tearDown

    def create(self, table, **fields):
        return self.api(self.staff, "POST", f"/admin/{table}", 201, **fields)["item"]["id"]

    def add_show(self, hall, time, movie=None):
        [(cinema,)] = self.rows("SELECT cinema_id FROM auditoriums WHERE id=?", hall)
        sid = self.create("showtimes", cinema_id=cinema, auditorium_id=hall, version="2D",
                          starts_at=f"{DAY}T{time}:00+08:00", movie_id=movie or self.show["movie_id"])
        self.create("ticket_prices", showtime_id=sid, name="adult", amount=300)
        return sid

    def setUp(self):
        test_backend.CinePass.setUp(self)
        self.hall = self.show["auditorium_id"]
        self.alias = self.create("auditoriums", cinema_id=self.show["cinema_id"],
                                 name="模擬 一廳", layout=[["F7", "F8"]])
        self.movie = self.create("movies", title="舊廳場次", duration_minutes=112)
        # Reverse hall and show ID order to catch independently sorted warning fields.
        self.late = self.add_show(self.alias, "20:00")
        self.early = self.add_show(self.hall, "19:30", self.movie)
        self.assertLess(self.late, self.early)
        self.assertGreater(self.alias, self.hall)

    def legacy(self, name="　模擬一廳\t"):
        # Only the legacy name and (in one test) missing running time bypass the API.
        self.sql.execute("UPDATE auditoriums SET name=? WHERE id=?", (name, self.alias))

    def ledger(self, stage):
        self.evidence(stage=stage, schedule=self.rows("""SELECT s.id,s.cinema_id,a.id,a.name,
            s.starts_at,s.active,m.duration_minutes FROM showtimes s JOIN auditoriums a ON a.id=s.auditorium_id
            JOIN movies m ON m.id=s.movie_id WHERE substr(s.starts_at,1,10)=? ORDER BY s.id""", DAY),
            orders=self.rows("""SELECT o.id,o.showtime_id,k.label,o.status,p.status,t.id
                FROM orders o JOIN order_items i ON i.order_id=o.id JOIN seats k ON k.id=i.seat_id
                LEFT JOIN payments p ON p.order_id=o.id LEFT JOIN tickets t ON t.item_id=i.id ORDER BY o.id"""))
        return self.state()

    def warnings(self, *pairs):
        entries = self.api(self.staff, "GET", "/admin/stats")["pending_conflicts"]
        halls = dict(self.rows("SELECT id,auditorium_id FROM showtimes"))
        conflicts = []
        for entry in entries:
            ids = entry["showtime_ids"]
            self.assertEqual(ids, sorted(ids))
            self.assertEqual(entry["auditorium_id"], halls[ids[0]])
            if entry["reason"] == CONFLICT:
                self.assertEqual(entry["auditorium_ids"], [halls[sid] for sid in ids])
                conflicts.append(tuple(ids))
            else:
                self.assertEqual((entry["reason"], ids), ("duration_missing", [self.early]))
        self.evidence(warnings=[(r["reason"], r["showtime_ids"], r.get("auditorium_ids")) for r in entries])
        self.assertCountEqual(conflicts, [tuple(sorted(pair)) for pair in pairs])

    def reserve(self, sid, label="F8", expected=201):
        [item] = self.rows("""SELECT k.id,p.id FROM showtime_seats ss JOIN seats k ON k.id=ss.seat_id
            JOIN ticket_prices p ON p.showtime_id=ss.showtime_id WHERE ss.showtime_id=? AND k.label=?
            AND ss.status='available' AND p.name='adult'""", sid, label)
        return self.api(self.b, "POST", "/orders", expected, showtime_id=sid,
                        items=[dict(seat_id=item[0], price_id=item[1])])

    def available(self, sid):
        shows = self.api(self.b, "GET", f"/showtimes?date={DAY}")["showtimes"]
        return next(s["bookable"] for s in shows if s["id"] == sid)

    def buy(self, sid):
        self.assertIs(self.available(sid), True)
        self.api(self.b, "GET", f"/showtimes/{sid}/seats")
        oid = self.reserve(sid)["order"]["id"]
        order = self.api(self.b, "POST", f"/orders/{oid}/pay", success=True)["order"]
        self.assertEqual(order["status"], "paid")
        self.assertTrue(order["items"][0]["ticket"]["id"])
        return oid

    def blocked(self, *shows, held=()):
        before = self.ledger("before_refusals")
        for sid in shows:
            self.assertIs(self.available(sid), False)
            seats = self.api(self.b, "GET", f"/showtimes/{sid}/seats", 409)
            self.assertEqual(seats["error"]["code"], CONFLICT)
            self.assertEqual(self.reserve(sid, "F7", 409)["error"]["code"], CONFLICT)
        for oid in held:
            reply = self.api(self.b, "POST", f"/orders/{oid}/pay", 409, success=True)
            self.assertEqual(reply["error"]["code"], CONFLICT)
        self.assertEqual(self.ledger("after_refusals"), before)
        self.evidence(seats_and_reserve_409=shows, payment_409=held, unchanged=sorted(before))

    def test_partial_overlap_both_ways_and_other_cinema(self):
        [(other,)] = self.rows("SELECT id FROM auditoriums WHERE cinema_id<>? AND name='模擬一廳'",
                               self.show["cinema_id"])
        foreign = self.add_show(other, "19:30")
        distinct = self.create("auditoriums", cinema_id=self.show["cinema_id"],
                               name="模擬1廳", layout=[["F8"]])
        neighbor = self.add_show(distinct, "19:30")
        self.warnings()
        # An internal space makes the names different. Both holds must succeed first.
        holds = [self.reserve(sid)["order"]["id"] for sid in (self.early, self.late)]
        self.legacy()
        self.warnings((self.early, self.late))
        self.blocked(self.early, self.late, held=holds)
        self.buy(foreign)
        self.buy(neighbor)
        self.ledger("other_cinema_and_distinct_name_sold")

    def test_touching_and_unclaimed_disabled_show(self):
        self.api(self.staff, "DELETE", f"/admin/showtimes/{self.late}")
        touching = self.add_show(self.alias, "21:22")
        self.legacy()
        self.warnings()
        self.ledger("before_touching")
        self.buy(self.early)
        self.buy(touching)
        self.ledger("after_touching")

    def release_hold(self, cancel):
        oid = self.reserve(self.early)["order"]["id"]
        self.api(self.staff, "DELETE", f"/admin/showtimes/{self.early}")
        self.legacy("模擬一廳")
        created = self.now
        self.now = created + 299.999
        self.warnings((self.early, self.late))
        self.blocked(self.late, held=[oid])
        if cancel:
            self.api(self.b, "POST", f"/orders/{oid}/cancel")
        else:
            self.now = created + 300
        self.warnings()
        self.assertEqual(self.rows("SELECT status FROM orders WHERE id=?", oid),
                         [("cancelled" if cancel else "expired",)])
        self.buy(self.late)
        self.ledger("released")

    def test_disabled_hold_cancelled(self):
        self.release_hold(True)

    def test_disabled_hold_expired(self):
        self.release_hold(False)

    def test_inactive_hall_retains_paid_claim(self):
        oid = self.buy(self.late)
        self.legacy()
        self.api(self.staff, "DELETE", f"/admin/auditoriums/{self.alias}")
        self.warnings((self.early, self.late))
        self.blocked(self.early)
        self.assertEqual(self.api(self.b, "GET", f"/orders/{oid}")["order"]["status"], "paid")

    def test_inactive_hall_releases_after_last_hold(self):
        oid = self.reserve(self.late)["order"]["id"]
        self.legacy()
        self.api(self.staff, "DELETE", f"/admin/auditoriums/{self.alias}")
        self.warnings((self.early, self.late))
        self.blocked(self.early, held=[oid])
        self.api(self.b, "POST", f"/orders/{oid}/cancel")
        self.warnings()
        self.assertEqual(self.rows("SELECT active FROM showtimes WHERE id=?", self.late), [(1,)])
        self.buy(self.early)
        self.ledger("inactive_hall_released")

    def test_only_overlapping_pairs_across_three_ids(self):
        third = self.create("auditoriums", cinema_id=self.show["cinema_id"],
                            name="第三廳", layout=[["F7", "F8"]])
        last = self.add_show(third, "21:22")
        self.legacy()
        self.sql.execute("UPDATE auditoriums SET name=? WHERE id=?", ("模擬一廳", third))
        # 19:30 and 21:22 only touch. The 20:00 screening spans both.
        self.warnings((self.early, self.late), (self.late, last))
        self.blocked(self.early, self.late, last)
        filtered = self.api(self.b, "GET", f"/showtimes?date={DAY}&movie_id={self.movie}")["showtimes"]
        self.assertEqual([(s["id"], s["bookable"]) for s in filtered], [(self.early, False)])
        self.api(self.staff, "DELETE", f"/admin/showtimes/{self.late}")
        self.warnings()
        self.buy(self.early)
        self.buy(last)
        self.ledger("middle_disabled")

    def test_disabled_paid_missing_duration_then_still_overlapping(self):
        distant = self.add_show(self.alias, "23:31")
        oid = self.buy(self.early)
        original = self.api(self.b, "GET", f"/orders/{oid}")["order"]
        self.api(self.staff, "DELETE", f"/admin/showtimes/{self.early}")
        self.legacy()
        self.warnings((self.early, self.late))
        self.blocked(self.late)
        # A paid claim with unknown duration cannot be cleared by the 240-minute estimate.
        self.sql.execute("UPDATE movies SET duration_minutes=NULL WHERE id=?", (self.movie,))
        self.warnings((self.early, self.late), (self.early, distant))
        self.blocked(self.late, distant)
        self.api(self.staff, "PATCH", f"/admin/movies/{self.movie}", duration_minutes=100)
        self.warnings((self.early, self.late))
        self.blocked(self.late)
        self.buy(distant)
        self.assertTrue(self.api(self.b, "GET", f"/orders/{oid}")["order"] == original,
                        "Original paid ticket changed")
        self.ledger("only_distant_reopened")


if __name__ == "__main__":
    unittest.main()
