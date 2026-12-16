"""Management HTTP tests for auditorium occupancy. Run with backend.test_slots."""
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from . import test_backend

SHOWS = "/admin/showtimes"


class ShowtimeSlots(unittest.TestCase):
    # Reuse the isolated fixture without discovering the original tests a second time.
    setUp = test_backend.CinePass.setUp
    tearDown = test_backend.CinePass.tearDown
    api = test_backend.CinePass.api
    rows = test_backend.CinePass.rows
    state = test_backend.CinePass.state
    owners = test_backend.CinePass.owners
    reserve = test_backend.CinePass.reserve
    evidence = test_backend.CinePass.evidence
    _legacy_overlap = test_backend.CinePass._legacy_overlap
    _slot_error = test_backend.CinePass._slot_error

    def payload(self, **changes):
        keys = ("cinema_id", "auditorium_id", "movie_id", "version", "starts_at")
        return {**{key: self.show[key] for key in keys}, **changes}

    def conflict(self, method, path, **data):
        def snapshot():
            return (self.rows("SELECT * FROM showtimes ORDER BY id"),
                    self.rows("SELECT * FROM audit_logs ORDER BY id"), self.state())

        before = snapshot()
        result = self.api(self.staff, method, path, 409, **data)
        self.assertEqual(result["error"]["code"], "showtime_conflict")
        self.assertEqual(snapshot(), before)

    def disable(self):
        item = self.api(self.staff, "DELETE", f"{SHOWS}/{self.sid}")["item"]
        self.assertEqual(item["active"], 0)

    def test_same_slot_ignores_movie_version_offset_and_source(self):
        movie = self.rows("SELECT id FROM movies WHERE id<>? LIMIT 1", self.show["movie_id"])[0][0]
        instant = datetime.fromisoformat(self.show["starts_at"])
        utc = instant.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        for changes in ({}, dict(movie_id=movie), dict(version="另一版本"), dict(starts_at=utc)):
            with self.subTest(changes=changes):
                self.conflict("POST", SHOWS, **self.payload(**changes))

        # The admin API does not accept source. Seed a different source in this case only.
        self.sql.execute("UPDATE showtimes SET source='legacy' WHERE id=?", (self.sid,))
        self.conflict("POST", SHOWS, **self.payload())
        self.evidence(occupied=self.show["starts_at"], equivalent=utc, rejected=5,
                      error="409 showtime_conflict", rollback=True)

    def test_separate_hall_or_start_and_reschedule(self):
        hall = self.api(self.staff, "POST", "/admin/auditoriums", 201,
                        cinema_id=self.show["cinema_id"], name="加開廳", layout=[["A1"]])["item"]
        parallel = self.api(self.staff, "POST", SHOWS, 201, **self.payload(auditorium_id=hall["id"]))["item"]
        later = self.api(self.staff, "POST", SHOWS, 201,
                         **self.payload(starts_at="2026-12-17T23:31:00+08:00"))["item"]
        path = f"{SHOWS}/{later['id']}"
        self.conflict("PATCH", path, starts_at=self.show["starts_at"], version="改期", surcharge=25)
        moved = self.api(self.staff, "PATCH", path, starts_at="2026-12-17T23:32:00+08:00")["item"]
        self.assertEqual(moved["starts_at"], "2026-12-17T23:32:00+08:00")
        edited = self.api(self.staff, "PATCH", path, version="改版")["item"]
        self.assertEqual(edited["version"], "改版")
        self.assertEqual(parallel["starts_at"], self.show["starts_at"])
        self.evidence(parallel_hall=parallel["auditorium_id"], later=later["starts_at"],
                      conflict=409, moved=moved["starts_at"], edit=edited["version"])

    def test_disabled_slot_reuse_and_reactivation(self):
        self.disable()
        replacement = self.api(self.staff, "POST", SHOWS, 201, **self.payload())["item"]
        self.assertNotEqual(replacement["id"], self.sid)
        path = f"{SHOWS}/{self.sid}"
        self.conflict("PATCH", path, active=1)
        self.api(self.staff, "DELETE", f"{SHOWS}/{replacement['id']}")
        restored = self.api(self.staff, "PATCH", path, active=1)["item"]
        self.assertEqual(restored["active"], 1)
        self.evidence(disabled=self.sid, replacement=replacement["id"],
                      blocked_reactivation=409, restored=restored["id"])

    def test_disabled_paid_slot_still_occupied(self):
        order = self.reserve(self.a, "F5")
        self.api(self.a, "POST", f"/orders/{order['id']}/pay", success=True)
        self.disable()
        self.now += 300
        self.conflict("POST", SHOWS, **self.payload())
        self.conflict("PATCH", f"{SHOWS}/{self.other['id']}", starts_at=self.show["starts_at"])
        self.assertEqual(self.owners()[0], ("F5", "sold", order["id"]))
        self.evidence(disabled=self.sid, create=409, reschedule=409, seat=self.owners()[0])

    def test_disabled_hold_blocks_until_exact_expiry(self):
        order = self.reserve(self.a, "F5")
        self.disable()
        start = self.now
        self.now = start + 299.999
        self.conflict("POST", SHOWS, **self.payload())
        self.assertEqual(self.owners()[0], ("F5", "held", order["id"]))
        self.now = start + 300
        replacement = self.api(self.staff, "POST", SHOWS, 201, **self.payload())["item"]
        self.assertEqual(self.rows("SELECT status FROM orders WHERE id=?", order["id"]), [("expired",)])
        self.assertEqual(self.owners()[0], ("F5", "available", None))
        self.evidence(disabled=self.sid, t299_999=409, t300=201, replacement=replacement["id"],
                      original_seat=self.owners()[0])

    def test_concurrent_creation_commits_one_show(self):
        second = self.app.test_client()
        self.api(second, "POST", "/auth/login", username="operator", password=self.secret)
        barrier = threading.Barrier(2)
        local = "2026-12-17T23:31:00+08:00"

        def create(client, starts_at):
            barrier.wait(timeout=5)
            return client.post("/api" + SHOWS, json=self.payload(starts_at=starts_at))

        with ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(create, (self.staff, second), (local, "2026-12-17T15:31:00Z")))
        replies.sort(key=lambda response: response.status_code)
        self.assertEqual([response.status_code for response in replies], [201, 409])
        self.assertEqual(replies[1].json["error"]["code"], "showtime_conflict")
        winner = replies[0].json["item"]["id"]
        self.assertEqual(self.rows("SELECT id FROM showtimes WHERE auditorium_id=? AND starts_at=?",
                                   self.show["auditorium_id"], local), [(winner,)])
        self.assertEqual(self.rows("SELECT count(*) FROM seat_snapshots WHERE showtime_id=?", winner), [(1,)])
        self.assertEqual(self.rows("SELECT count(*) FROM showtime_seats WHERE showtime_id=?", winner),
                         [(len(self.seats),)])
        self.assertEqual(self.rows("SELECT count(*) FROM audit_logs WHERE action='admin.showtimes.post'"),
                         [(1,)])
        self.evidence(statuses=[201, 409], winner=winner, snapshots=1, seats=len(self.seats), audits=1)

    def test_admin_show_first_then_import_and_id_backfill(self):
        # Admin rows have no external_id, so the catalog lookup by ID cannot see them.
        free = "2026-12-23T19:30:00+08:00"
        manual = self.api(self.staff, "POST", SHOWS, 201, **self.payload(starts_at=free))["item"]
        self.assertIsNone(manual["external_id"])
        catalog = json.loads(self.catalog.read_bytes())
        show = next(s for s in catalog["showtimes"] if s["id"] == "sim-15-1-20261217-1930")
        show = dict(show, starts_at="2026-12-23T11:30:00Z")
        show.pop("id")

        def load(**changes):
            self.catalog.write_text(json.dumps(dict(catalog, showtimes=[dict(show, **changes)])))

        query = "SELECT * FROM showtimes ORDER BY id"
        before, state = self.rows(query), self.state()
        for changes in ({}, dict(id="sim-late")):
            load(**changes)
            self._slot_error(self.staff, "POST", "/admin/import")
            self.assertEqual((self.rows(query), self.state()), (before, state))

        self.api(self.staff, "DELETE", f"{SHOWS}/{manual['id']}")
        load()
        self.assertEqual(self.api(self.staff, "POST", "/admin/import")["added"]["showtimes"], 1)
        row = "SELECT id,external_id FROM showtimes WHERE starts_at=? AND active"
        (sid, fallback), = self.rows(row, free)
        self.assertTrue(fallback.startswith("["))
        imported = next(s for s in self.api(self.a, "GET", "/showtimes?date=2026-12-23")["showtimes"])
        order = self.reserve(self.a, "F8", show=imported)
        state = self.state()
        load(id="sim-late")
        self.assertFalse(any(self.api(self.staff, "POST", "/admin/import")["added"].values()))
        self.assertEqual(self.rows(row, free), [(sid, "sim-late")])
        self.assertEqual(self.state(), state)
        self.conflict("PATCH", f"{SHOWS}/{manual['id']}", active=1)
        self.evidence(manual_external_id=None, import_without_id=409, import_with_id=409,
                      after_disable=sid, backfilled="sim-late", order_kept=order["id"], reactivate=409)

    def test_legacy_bookable_agrees_with_sales(self):
        # The other show is disabled but still owns the slot through a hold.
        hidden = self.reserve(self.b, "F8", show=self.other)
        self._legacy_overlap(active=0)

        def listed():
            shows = self.api(self.a, "GET", "/showtimes?date=2026-12-17")["showtimes"]
            return {s["id"]: s["bookable"] for s in shows if s["id"] in (self.sid, self.other["id"])}

        def closed():
            self.assertEqual(listed(), {self.sid: False})
            self._slot_error(self.a, "GET", self.map_path)
            self._slot_error(self.a, "POST", "/orders", showtime_id=self.sid,
                             items=[dict(seat_id=self.seats["F8"], price_id=self.price)])

        closed()
        self.now += 299.999
        closed()
        self.now += 0.001
        self.assertEqual(listed(), {self.sid: True})
        order = self.reserve(self.a, "F8")
        late = self.api(self.b, "POST", f"/orders/{hidden['id']}/pay", 409, success=True)["error"]
        self.assertEqual(late["code"], "order_expired")
        self.api(self.a, "POST", f"/orders/{order['id']}/pay", success=True)
        self.assertEqual(self.rows("SELECT count(*) FROM tickets"), [(1,)])
        self.conflict("PATCH", f"{SHOWS}/{self.other['id']}", active=1)
        self.evidence(hidden_hold=False, t299_999=False, t300=True, old_hold_pay=409,
                      tickets=1)
