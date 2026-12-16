"""Hall hours, payment races, lock waits and broken transactions. Run with backend.test_conflicts."""
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from itertools import pairwise
from unittest.mock import patch

from . import orders, test_backend
from .app import ROOT

SHOWS = "/admin/showtimes"


class Conflicts(unittest.TestCase):
    # Reuse the isolated fixture without discovering the original tests a second time.
    setUp = test_backend.CinePass.setUp
    api = test_backend.CinePass.api
    rows = test_backend.CinePass.rows
    state = test_backend.CinePass.state
    reserve = test_backend.CinePass.reserve
    evidence = test_backend.CinePass.evidence

    tearDown = test_backend.CinePass.tearDown

    def audit(self):
        return test_backend.audit_database(self.rows)

    def add(self, starts_at, movie=None, expected=201, **changes):
        fields = {k: self.show[k] for k in ("cinema_id", "auditorium_id", "movie_id", "version")}
        fields.update(changes, starts_at=starts_at)
        if movie:
            fields["movie_id"] = movie
        return self.change("POST", SHOWS, expected, **fields)

    def film(self, title, **fields):
        return self.api(self.staff, "POST", "/admin/movies", 201, title=title, **fields)["item"]["id"]

    def change(self, method, path, expected=200, **fields):
        """A refused change must leave every business table as it was."""
        def business():
            return [self.rows(f"SELECT * FROM {t} ORDER BY id") for t in ("movies", "showtimes", "seats")]
        before = business(), self.state()
        result = self.api(self.staff, method, path, expected, **fields)
        if expected == 409:
            self.assertEqual(result["error"]["code"], "showtime_conflict")
            self.assertEqual((business(), self.state()), before)
            return result["error"]["message"]
        return result.get("item")

    def order_view(self, *ids):
        marks = ",".join("?" * len(ids))
        return self.rows(f"""SELECT o.id,o.status,o.total,s.label,ss.status,p.status,t.id IS NOT NULL
            FROM orders o JOIN order_items i ON i.order_id=o.id JOIN seats s ON s.id=i.seat_id
            JOIN showtime_seats ss ON ss.showtime_id=o.showtime_id AND ss.seat_id=i.seat_id
            LEFT JOIN payments p ON p.order_id=o.id LEFT JOIN tickets t ON t.item_id=i.id
            WHERE o.id IN ({marks}) ORDER BY o.id,s.label""", *ids)

    def test_G5_seed_has_no_overlap(self):
        # setUp already imported all 42 shows through the production check.
        gaps = []
        for (hall,) in self.rows("SELECT id FROM auditoriums"):
            shows = self.rows("""SELECT unixepoch(starts_at),duration_minutes FROM showtimes s JOIN movies m
                                 ON m.id=s.movie_id WHERE auditorium_id=? ORDER BY 1""", hall)
            gaps += [(b[0] - a[0]) // 60 - a[1] for a, b in pairwise(shows)]
        self.assertEqual(self.rows("SELECT count(*) FROM showtimes"), [(42,)])
        self.assertEqual((min(gaps), self.audit()), (38, []))
        self.assertFalse(any(self.api(self.staff, "POST", "/admin/import")["added"].values()))
        self.evidence(shows=42, smallest_gap_minutes=min(gaps), refused=0)

    def test_G5_every_entry_point(self):
        # Hall on 12/17: 14:00-15:52, 16:45-18:23, 19:30-21:22.
        day = "2026-12-17T{}:00+08:00".format
        message = self.add(day("18:00"), expected=409)
        self.assertIn("16:45", message)
        self.assertIn("18:23", message)
        short = self.film("短片", duration_minutes=67)
        fitted = self.add(day("18:23"), short)
        path, film = f"{SHOWS}/{fitted['id']}", f"/admin/movies/{short}"
        self.change("PATCH", film, 409, duration_minutes=68)
        self.change("PATCH", film, duration_minutes=60)
        self.change("PATCH", path, 409, starts_at="2026-12-17T10:31:00Z")
        self.change("PATCH", path, 409, movie_id=self.show["movie_id"])
        self.change("DELETE", path)
        self.change("PATCH", film, duration_minutes=90)
        self.change("PATCH", path, 409, active=1)
        # Around midnight and across offsets.
        late = self.add(day("23:30"))
        self.add(day("19:31"), expected=409)
        self.change("PATCH", f"{SHOWS}/{late['id']}", 409, starts_at=day("19:32"))
        self.add("2026-12-17T16:30:00Z", expected=409)
        self.add("2026-12-18T01:22:00+08:00", short)
        hall = self.api(self.staff, "POST", "/admin/auditoriums", 201, cinema_id=self.show["cinema_id"],
                        name="二廳", layout=[["A1"]])["item"]["id"]
        self.add(day("18:00"), auditorium_id=hall)
        self.assertEqual(self.audit(), [])
        self.evidence(create=409, touching=201, lengthen_movie=409, shorten_movie=200, reschedule=409,
                      change_movie=409, reactivate=409, midnight=409, late=late["id"], other_hall=201,
                      superseded={"19:31": 409, "19:32": 409}, message=message)

    def test_G5_missing_running_time_reserves_four_hours(self):
        unknown = self.film("片長未定")
        for instant in ("2026-12-17T19:31:00+08:00", "2026-12-17T11:30:00Z"):
            message = self.add(instant, unknown, expected=409)
            self.assertIn("片長未填，暫以 240 分鐘計算，請補片長", message)
        show = self.add("2026-12-17T22:00:00+08:00", unknown)
        following = self.add("2026-12-18T02:00:00+08:00")
        self.assertEqual(self.audit(), [])
        # Simulate a legacy pair overlapping by one microsecond, then compare
        # the standalone SQL result to the application's half-open interval.
        self.sql.execute("UPDATE showtimes SET starts_at=? WHERE id=?",
                         ("2026-12-18T01:59:59.999999+08:00", following["id"]))
        overlap = [("hall_overlap", show["id"], following["id"])]
        self.assertEqual(self.audit(), overlap)
        self.change("PATCH", f"/admin/movies/{unknown}", 409, duration_minutes=300)
        self.assertEqual(self.rows("SELECT duration_minutes FROM movies WHERE id=?", unknown), [(None,)])
        self.change("PATCH", f"/admin/movies/{unknown}", duration_minutes=240)
        self.assertEqual(self.audit(), overlap)
        self.change("PATCH", f"/admin/movies/{unknown}", duration_minutes=100)
        self.assertEqual(self.audit(), [])
        self.evidence(inside_other_show=409, same_start=409, legacy_microsecond=overlap,
                      extend_to_300=409, confirm_240=200, shorten_to_100=200, final_audit=[])

    def test_G5_import_rolls_back(self):
        catalog = json.loads(self.catalog.read_bytes())
        show = next(s for s in catalog["showtimes"] if s["id"] == "sim-15-1-20261217-1930")
        results = []
        for times in (("2026-12-17T21:00:00+08:00",),
                      ("2026-12-23T19:30:00+08:00", "2026-12-23T21:21:00+08:00")):
            new = [dict(show, id=f"sim-x{i}", starts_at=t) for i, t in enumerate(times)]
            self.catalog.write_text(json.dumps(dict(catalog, showtimes=catalog["showtimes"] + new)))
            self.change("POST", "/admin/import", 409)
            results.append(self.rows("SELECT status,detail FROM import_logs ORDER BY id DESC LIMIT 1")[0])
        new[1]["starts_at"] = "2026-12-23T21:22:00+08:00"
        self.catalog.write_text(json.dumps(dict(catalog, showtimes=catalog["showtimes"] + new)))
        added = self.api(self.staff, "POST", "/admin/import")["added"]["showtimes"]
        self.assertEqual((results, added), ([("failed", "showtime_conflict")] * 2, 2))
        self.evidence(existing_overlap=409, within_batch=409, touching_added=added, logs=results)

    def test_G5_overlap_with_disabled_claims(self):
        start = self.now
        self.reserve(self.a, "F8")
        self.change("DELETE", f"{SHOWS}/{self.sid}")
        self.now = start + 299.999
        later = "2026-12-17T20:30:00+08:00"
        self.add(later, expected=409)
        self.now = start + 300
        created = self.add(later)
        paid = self.reserve(self.b, "F8", show=self.other)["id"]
        self.api(self.b, "POST", f"/orders/{paid}/pay", success=True)
        self.change("DELETE", f"{SHOWS}/{self.other['id']}")
        self.add("2026-12-17T13:00:00+08:00", expected=409)
        self.evidence(active_hold=409, expired_release=created["id"], paid_block=409)

    def test_G5_concurrent_distinct_starts(self):
        other = self.app.test_client()
        self.api(other, "POST", "/auth/login", username="operator", password=self.secret)
        fields = {k: self.show[k] for k in ("cinema_id", "auditorium_id", "movie_id", "version")}
        gate = threading.Barrier(2)

        def send(client, hour):
            gate.wait(timeout=5)
            return client.post("/api" + SHOWS,
                               json=dict(fields, starts_at=f"2026-12-24T{hour}:00:00+08:00"))

        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(send, [self.staff, other], [13, 14]))
        self.assertEqual(sorted(r.status_code for r in responses), [201, 409])
        self.assertEqual([r.json["error"]["code"] for r in responses if r.status_code == 409],
                         ["showtime_conflict"])
        self.assertEqual(self.audit(), [])
        self.assertEqual(self.rows("SELECT count(*) FROM showtimes"), [(43,)])
        self.evidence(statuses=[r.status_code for r in responses], rows=43, overlaps=[])

    def test_G5_legacy_overlap_stops_both_sales(self):
        held = self.reserve(self.b, "F8", show=self.other)
        self.sql.execute("UPDATE showtimes SET starts_at='2026-12-17T19:00:00+08:00' WHERE id=?",
                         (self.other["id"],))
        self.assertEqual(self.audit(), [("hall_overlap", self.other["id"], self.sid)])
        before = self.state()
        shows = self.api(self.a, "GET", "/showtimes?date=2026-12-17")["showtimes"]
        flags = [s["bookable"] for s in shows if s["id"] in (self.sid, self.other["id"])]
        self.assertEqual(flags, [False, False])
        for show in (self.other, self.show):
            self.api(self.a, "GET", f"/showtimes/{show['id']}/seats", 409)
            self.reserve(self.a, "F6", show=show, expected=409)
        self.api(self.b, "POST", f"/orders/{held['id']}/pay", 409, success=True)
        self.assertEqual(before, self.state())
        path = f"{SHOWS}/{self.other['id']}"
        self.change("PATCH", path, surcharge=10)
        self.assertFalse(any(self.api(self.staff, "POST", "/admin/import")["added"].values()))
        self.assertEqual(before, self.state())
        self.change("DELETE", path)
        self.change("PATCH", path, 409, active=1)
        self.reserve(self.a, "F8", expected=409)
        self.assertEqual(before, self.state())
        self.evidence(bookable=flags, held=self.order_view(held["id"]), pay=409,
                      reprice=200, reimport_unchanged=True, disable=200, reactivate=409)
        self.api(self.b, "POST", f"/orders/{held['id']}/cancel")
        self.assertEqual(self.reserve(self.a, "F8")["status"], "held")

    def test_C12_disabled_unknown_claim_cannot_time_out_by_estimate(self):
        # A provisional 240-minute end is not a release for an existing order.
        early = self.other["id"]
        paid = self.reserve(self.a, "F8", show=self.other)["id"]
        self.api(self.a, "POST", f"/orders/{paid}/pay", success=True)
        pending = self.film("無確定散場時間")
        self.sql.execute("UPDATE showtimes SET active=0,movie_id=? WHERE id=?", (pending, early))
        before = self.state()
        # Day's 14:00 show has a ticket. Even 19:30 is unsafe until duration is confirmed.
        flags = self.api(self.b, "GET", f"/showtimes?movie_id={self.show['movie_id']}")["showtimes"]
        self.assertFalse(next(s["bookable"] for s in flags if s["id"] == self.sid))
        self.reserve(self.b, "F8", expected=409)
        pending_pairs = self.api(self.staff, "GET", "/admin/stats")["pending_conflicts"]
        self.assertIn([early, self.sid], [r["showtime_ids"] for r in pending_pairs])
        self.change("PATCH", f"/admin/movies/{pending}", duration_minutes=100)
        self.assertEqual(self.api(self.staff, "GET", "/admin/stats")["pending_conflicts"], [])
        self.assertEqual(before, self.state())
        self.evidence(early=early, later=self.sid, actual_start_gap_minutes=330, blocked=409,
                      before=self.order_view(paid), confirmed=100, actions=self.rows(
                          "SELECT action FROM audit_logs ORDER BY id"))
        self.assertEqual(self.reserve(self.b, "F8")["status"], "held")

    def test_guard_http_errors_and_partial_sale(self):
        # Inject faults only in this isolated file. All three API paths see a
        # real SQLITE_CONSTRAINT_TRIGGER, never a mock IntegrityError.
        order = self.reserve(self.a, "F5", "F6")["id"]
        path = f"/orders/{order}/pay"
        before, view = self.state(), self.order_view(order)
        catalog = json.loads(self.catalog.read_bytes())
        first = next(s for s in catalog["showtimes"] if s["id"] == "sim-15-1-20261217-1930")
        catalog["showtimes"] = [dict(first, id="sim-new", starts_at="2026-12-23T10:00:00Z")]
        self.catalog.write_text(json.dumps(catalog))
        errors = []
        for event, method, client, url, fields in (
            ("BEFORE INSERT ON tickets", "POST", self.a, path, {"success": True}),
            ("BEFORE UPDATE ON movies", "PATCH", self.staff,
             f"/admin/movies/{self.show['movie_id']}", {"title": "未生效"}),
            ("BEFORE INSERT ON showtime_seats", "POST", self.staff, "/admin/import", {}),
        ):
            self.sql.execute(f"CREATE TRIGGER fault {event} BEGIN SELECT RAISE(ABORT,'test_guard'); END")
            error = self.api(client, method, url, 500, **fields)["error"]
            self.assertEqual(error["code"], "integrity_violation")
            errors.append((url, error["code"]))
            self.assertEqual((self.state(), self.order_view(order)), (before, view))
            self.assertEqual(self.rows("SELECT count(*) FROM showtimes"), [(42,)])
            self.sql.execute("DROP TRIGGER fault")
        self.assertEqual(self.rows("SELECT status,detail FROM import_logs ORDER BY id DESC LIMIT 1"),
                         [("failed", "integrity_violation")])
        self.sql.execute(f"""CREATE TRIGGER skip_sale BEFORE UPDATE ON showtime_seats
            WHEN NEW.status='sold' AND NEW.seat_id={self.seats['F6']}
            BEGIN SELECT RAISE(IGNORE); END""")
        self.assertEqual(self.api(self.a, "POST", path, 409, success=True)["error"]["code"],
                         "seat_unavailable")
        self.assertEqual((self.state(), self.order_view(order)), (before, view))
        self.sql.execute("DROP TRIGGER skip_sale")
        self.api(self.a, "POST", path, success=True)
        self.evidence(aborts=errors, skipped_sale=409, before=view, after_rollbacks=view,
                      after_retry=self.order_view(order))

    def test_G5_import_missing_duration_and_fractional_boundary(self):
        data = json.loads(self.catalog.read_bytes())
        movie = dict(data["movies"][0], id="sim-unknown")
        del movie["duration_minutes"]
        data["movies"].append(movie)
        template = next(s for s in data["showtimes"] if s["id"] == "sim-15-1-20261217-1930")
        show = dict(template, id="sim-short", movie_id=movie["id"],
                    starts_at="2026-12-17T19:30:00.000001+08:00")
        data["showtimes"] = [show]
        self.catalog.write_text(json.dumps(data))
        self.assertIn("240 分鐘", self.change("POST", "/admin/import", 409))
        show["starts_at"] = "2026-12-18T23:30:00+08:00"
        self.catalog.write_text(json.dumps(data))
        self.assertEqual(self.api(self.staff, "POST", "/admin/import")["added"]["showtimes"], 1)
        self.assertEqual(self.audit(), [])
        mid = self.rows("SELECT id FROM movies WHERE external_id='sim-unknown'")[0][0]
        self.assertEqual(self.rows("SELECT duration_minutes FROM movies WHERE id=?", mid), [(None,)])
        self.change("PATCH", f"/admin/movies/{mid}", duration_minutes=100)
        self.add("2026-12-17T21:21:59.999999+08:00", expected=409)
        self.add("2026-12-17T21:22:00+08:00")
        self.assertEqual(self.audit(), [])
        self.evidence(missing_collision=409, missing_free=200, filled=200, one_microsecond_overlap=409, touching=201)

    def test_C8_C15_repeat_hold_then_reimport_with_payment(self):
        order = self.reserve(self.a, "F8")["id"]
        view = self.order_view(order)
        self.reserve(self.a, "F8", expected=409)
        self.assertEqual(self.order_view(order), view)
        self.assertEqual([o["id"] for o in self.api(self.a, "GET", "/orders")["orders"]], [order])
        gate = threading.Barrier(2)

        def post(client, url, **body):
            gate.wait(timeout=5)
            return self.api(client, "POST", url, **body)

        with ThreadPoolExecutor(2) as pool:
            paid = pool.submit(post, self.a, f"/orders/{order}/pay", success=True)
            loaded = pool.submit(post, self.staff, "/admin/import")
        self.assertEqual(paid.result()["order"]["status"], "paid")
        self.assertFalse(any(loaded.result()["added"].values()))
        self.assertEqual(self.order_view(order)[0][4:], ("sold", "success", 1))
        self.evidence(repeated=409, reimport_added=0, before=view, after=self.order_view(order))

    def test_C5_pay_and_cancel_together(self):
        twin = self.app.test_client()
        self.api(twin, "POST", "/auth/login", username="alice", password=self.secret)
        wins, examples = [], {}
        for attempt in range(20):
            # Some 3D sessions start with F5 unavailable.
            pair = ("F5", "F6") if self.rows(
                "SELECT 1 FROM showtime_seats WHERE showtime_id=? AND seat_id=? AND status='available'",
                self.show["id"], self.seats["F5"]) else ("F7", "F8")
            order = self.reserve(self.a, *pair)["id"]
            before = self.order_view(order)
            gate = threading.Barrier(2)

            def send(client, action, data):
                gate.wait(timeout=5)
                return client.post(f"/api/orders/{order}/{action}", json=data)

            calls = [(self.a, "pay", {"success": True}), (twin, "cancel", {})]
            with ThreadPoolExecutor(2) as pool:
                pending = {args[1]: pool.submit(send, *args) for args in
                           (calls if attempt % 2 else reversed(calls))}
            pay, cancel = pending["pay"].result(), pending["cancel"].result()
            self.assertEqual(sorted((pay.status_code, cancel.status_code)), [200, 409])
            loser = cancel if pay.status_code == 200 else pay
            self.assertEqual(loser.json["error"]["code"], "order_conflict")
            after = self.order_view(order)
            final = self.rows("SELECT status FROM orders WHERE id=?", order)[0][0]
            self.assertEqual(final, "paid" if pay.status_code == 200 else "cancelled")
            self.assertEqual({row[4:] for row in after},
                             {("sold", "success", 1) if final == "paid" else ("available", None, 0)})
            wins.append(final)
            if final == "paid":
                # Sold seats stay sold, so the next round needs another screening.
                self.show = next(s for s in self.api(self.a, "GET", "/showtimes")["showtimes"]
                                 if s["auditorium_id"] == self.show["auditorium_id"] and s["bookable"]
                                 and not self.rows("SELECT 1 FROM orders WHERE showtime_id=?", s["id"]))
            examples.setdefault(final, dict(before=before, after=after))
        # Each order of arrival, without a race.
        for label, actions in (("F7", ("pay", "cancel")), ("F8", ("cancel", "pay"))):
            order = self.reserve(self.a, label)["id"]
            for action, code in zip(actions, (200, 409)):
                self.api(self.a, "POST", f"/orders/{order}/{action}", code, success=True)
        self.evidence(rounds=20, paid_won=wins.count("paid"), cancel_won=wins.count("cancelled"),
                      loser="409 order_conflict", examples=examples)

    def test_C10_real_lock_times_out(self):
        held = self.reserve(self.a, "F5")["id"]
        clients = [self.app.test_client() for _ in range(5)]
        for client, name in zip(clients, ("alice", "alice", "bob", "bob", "operator")):
            self.api(client, "POST", "/auth/login", username=name, password=self.secret)
        calls = [("POST", f"/orders/{held}/pay", {"success": True}), ("POST", f"/orders/{held}/cancel", {}),
                 ("POST", "/orders", dict(showtime_id=self.sid, items=[
                     dict(seat_id=self.seats["F8"], price_id=self.price)])),
                 ("GET", "/showtimes", None), ("PATCH", f"{SHOWS}/{self.other['id']}", {"surcharge": 5})]
        before, view = self.state(), self.order_view(held)
        initial = hashlib.sha256(self.dbfile.read_bytes()).hexdigest()

        def send(client, call):
            start = time.monotonic()
            reply = client.open("/api" + call[1], method=call[0], json=call[2])
            return reply.status_code, reply.json.get("error", {}).get("code"), time.monotonic() - start

        with ThreadPoolExecutor(5) as pool:
            # A second real connection owns the write lock for the whole wait.
            self.sql.execute("BEGIN IMMEDIATE")
            try:
                replies = list(pool.map(send, clients, calls))
            finally:
                self.sql.execute("ROLLBACK")
            self.assertEqual({r[:2] for r in replies}, {(503, "database_unavailable")})
            waits = [r[2] for r in replies]
            self.assertTrue(9 < min(waits) and max(waits) < 15, waits)
            self.assertEqual((self.state(), self.order_view(held)), (before, view))
            final = hashlib.sha256(self.dbfile.read_bytes()).hexdigest()
            self.assertEqual(initial, final)
            # A shorter lock is waited out, and the original order is still payable.
            self.sql.execute("BEGIN IMMEDIATE")
            try:
                waiting = pool.submit(send, clients[0], calls[0])
                time.sleep(0.5)
                self.assertFalse(waiting.done())
            finally:
                self.sql.execute("ROLLBACK")
            self.assertEqual(waiting.result()[:2], (200, None))
        self.evidence(requests=[c[1] for c in calls], status=503, waited=[round(w, 1) for w in waits],
                      file_before=initial, file_after=final, before=view, after_timeout=view, after_retry=self.order_view(held))

    def test_C10_other_database_errors_are_not_busy(self):
        self.app.config.update(TESTING=False, PROPAGATE_EXCEPTIONS=False)
        state = self.state()
        self.sql.execute("ALTER TABLE audit_logs RENAME COLUMN detail TO broken")
        error = self.reserve_error(500)
        self.assertEqual(error["code"], "database_error")
        self.assertEqual(self.state(), state)
        self.sql.execute("ALTER TABLE audit_logs RENAME COLUMN broken TO detail")
        order = self.reserve(self.a, "F8")
        self.evidence(schema_fault="500 database_error", unchanged=True, after_repair=order["status"])

    def reserve_error(self, status):
        return self.api(self.a, "POST", "/orders", status, showtime_id=self.sid, items=[
            dict(seat_id=self.seats["F8"], price_id=self.price)])["error"]

    def test_C11_failure_halfway_through_payment(self):
        self.app.config.update(TESTING=False, PROPAGATE_EXCEPTIONS=False)
        order = self.reserve(self.a, "F5", "F6")["id"]
        before, view, path = self.state(), self.order_view(order), f"/orders/{order}/pay"
        # The first ticket is already written when the second one fails.
        with patch.object(orders, "token_urlsafe", side_effect=["first", RuntimeError("boom")]) as tokens:
            self.assertEqual(self.api(self.a, "POST", path, 500, success=True)["error"]["code"], "http_500")
        self.assertEqual(tokens.call_count, 2)
        self.assertEqual((self.state(), self.order_view(order)), (before, view))

        # The whole process dies at the same point, with the transaction still open.
        script = """
import os, sys
from backend import orders
from backend.app import create_app
tokens = iter(["first"])
orders.token_urlsafe = lambda _: next(tokens, None) or os._exit(9)
app = create_app(dict(DATABASE=sys.argv[1], CATALOG=sys.argv[2], CLOCK=lambda: float(sys.argv[3])))
client = app.test_client()
login = client.post("/api/auth/login", json=dict(username="alice", password=os.environ["CASE_SECRET"]))
assert login.status_code == 200
client.post("/api" + sys.argv[4], json=dict(success=True))
"""
        done = subprocess.run(
            [sys.executable, "-B", "-c", script, self.dbfile, self.catalog, str(self.now), path],
            cwd=ROOT, env=dict(os.environ, CASE_SECRET=self.secret), timeout=30)
        self.assertEqual(done.returncode, 9)
        self.assertEqual((self.state(), self.order_view(order)), (before, view))
        self.api(self.a, "POST", path, success=True)
        self.evidence(before=view, exception=500, killed_exit=9, after_both=view,
                      after_retry=self.order_view(order))


if __name__ == "__main__":
    unittest.main()
