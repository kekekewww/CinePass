"""CP41-B. Run from the project root with python -B -m unittest -v backend.test_backend."""
import base64
import hashlib
import json
import os
import secrets
import sqlite3
import tempfile
import threading
import unittest
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from . import core
from .app import ROOT, create_app

START = datetime.fromisoformat("2026-12-16T12:00:00+08:00").timestamp()
SOURCE = ROOT / "data/catalog.json"


# Existing assertions cover the original G1–G5 reports. Review findings have a separate contract.
AUDIT_SQL, _, REVIEW_SQL = (ROOT / "backend/check_consistency.sql").read_text(
    encoding="utf-8").partition("-- G5 manual review")


def audit_database(rows):
    return [row for sql in AUDIT_SQL.split(";") if "SELECT" in sql for row in rows(sql)]


class CinePass(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="cp41-", dir=ROOT / "backend")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.dbfile = self.base / "case.sqlite"
        self.now = START
        self.catalog = self.base / "catalog.json"
        self.catalog.write_bytes(SOURCE.read_bytes())
        self.config = dict(TESTING=True, CATALOG=self.catalog, CLOCK=lambda: self.now,
                           DATABASE=self.dbfile, DEMO=False)
        self.app = create_app(self.config)
        self.sql = sqlite3.connect(self.dbfile, isolation_level=None)
        self.addCleanup(self.sql.close)
        self.a, self.b, self.staff = (self.app.test_client() for _ in range(3))
        self.secret = secrets.token_urlsafe()
        for client, name in ((self.a, "alice"), (self.b, "bob")):
            self.api(client, "POST", "/auth/register", 201, username=name, password=self.secret)
        result = self.app.test_cli_runner().invoke(
            args=["create-admin", "operator"], input=(self.secret + "\n") * 2)
        self.assertEqual(result.exit_code, 0, result.exception)
        self.api(self.staff, "POST", "/auth/login", username="operator", password=self.secret)
        shows = self.api(self.a, "GET", "/showtimes?date=2026-12-17")["showtimes"]
        self.show = next(s for s in shows if "大遠百" in s["cinema"] and "19:30" in s["starts_at"])
        self.other = next(s for s in shows if s["auditorium_id"] == self.show["auditorium_id"]
                          and "14:00" in s["starts_at"])
        self.sid = self.show["id"]
        self.price = self.show["prices"][0]["id"]
        self.map_path = f"/showtimes/{self.sid}/seats"
        self.seats = {s["label"]: s["id"] for s in self.api(self.a, "GET", self.map_path)["seats"]}

    def tearDown(self):
        self.assertEqual(self.rows("PRAGMA foreign_key_check"), [])
        self.assertEqual(self.rows("PRAGMA integrity_check"), [("ok",)])
        self.assertEqual(self.rows("SELECT count(*) FROM sqlite_schema WHERE type='table'"), [(17,)])
        issues = audit_database(self.rows)
        # Legacy collision cases deliberately leave overlapping showtimes in place.
        self.assertEqual([r for r in issues if r[0] != "hall_overlap"], [])
        self.evidence(tables=17, fk=0, integrity="ok", sold_paid_mismatch=0, overlaps=issues)

    def rows(self, query, *params):
        return self.sql.execute(query, params).fetchall()

    def evidence(self, **observations):
        print(json.dumps(dict(case=self._testMethodName, **observations), ensure_ascii=False), flush=True)

    def api(self, client, method, path, expected=200, **data):
        resp = client.open("/api" + path, method=method, **({} if method == "GET" else {"json": data}))
        self.assertEqual(resp.status_code, expected, (method, path, resp.status_code))
        self.assertTrue(resp.is_json)
        self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
        if expected >= 400:
            self.assertTrue(resp.json["error"]["code"])
        return resp.json

    def reserve(self, client, *labels, show=None, expected=201):
        show = show or self.show
        return self.api(client, "POST", "/orders", expected, showtime_id=show["id"],
                        items=[dict(seat_id=self.seats[x], price_id=show["prices"][0]["id"])
                               for x in labels]).get("order")

    def owners(self):
        return self.rows("""SELECT s.label,ss.status,ss.order_id FROM showtime_seats ss
                            JOIN seats s ON s.id=ss.seat_id WHERE ss.showtime_id=?
                            AND s.label IN ('F5','F6') ORDER BY s.label""", self.sid)

    def test_B01_factory_assets_search(self):
        front = self.base / "site"
        front.mkdir()
        (front / "index.html").write_text("CP41 fixture")
        with patch.dict(os.environ, CINEPASS_DB=str(self.base / "entry.sqlite"), CINEPASS_DEMO="0"):
            app = create_app()
        app.config["FRONTEND"] = front
        client = app.test_client()
        self.assertEqual(client.get("/health").json, {"status": "ok"})
        with client.get("/") as response:
            self.assertEqual(response.data, b"CP41 fixture")
        movies = self.api(client, "GET", "/movies?q=逆光")["movies"]
        self.assertEqual(len(movies), 1)
        with client.get(movies[0]["poster"]) as response:
            self.assertTrue(response.data and response.mimetype == "image/svg+xml")
        for path in ("/data/catalog.json", "/data/source/15.html", "/../catalog.json", "/backend/app.py"):
            self.assertEqual(client.get(path).status_code, 404)
        self.assertEqual(len(self.api(client, "GET", "/cinemas")["cinemas"]), 2)
        found = self.api(client, "GET", f"/showtimes?movie_id={movies[0]['id']}&date=2026-12-17")
        self.assertEqual(len(set(s["cinema_id"] for s in found["showtimes"])), 2)
        self.assertEqual(len(self.api(client, "GET", "/showtimes")["showtimes"]), 42)
        self.assertIn(None, self.api(client, "GET", self.map_path)["layout"][0])
        self.api(client, "GET", "/showtimes?date=2026-02-31", 400)
        self.assertEqual(client.post("/api/orders", data="x").status_code, 415)
        self.evidence(root="fixture 200", health="ok", cinemas=2, shows=42, public_files="poster only")

    def test_B02_race_and_atomicity(self):
        start = threading.Barrier(2)
        before = self.owners()

        def race(client):
            start.wait(timeout=5)
            return client.post("/api/orders", json=dict(showtime_id=self.sid, items=[
                dict(seat_id=self.seats["F5"], price_id=self.price)])).status_code

        with ThreadPoolExecutor(2) as pool:
            statuses = list(pool.map(race, [self.a, self.b]))
        self.assertEqual(sorted(statuses), [201, 409])
        loser = [self.a, self.b][statuses.index(409)]
        after = self.owners()
        self.reserve(loser, "F6", "F5", expected=409)
        self.assertEqual(after, self.owners())
        self.assertEqual(self.rows("SELECT count(*) FROM order_items"), [(1,)])
        self.assertEqual(self.rows("SELECT count(*) FROM orders"), [(1,)])
        self.reserve(loser, "F6", "F6", expected=400)
        self.reserve(loser, "B2", expected=409)
        self.api(loser, "POST", "/orders", 409, showtime_id=self.sid, items=[
            dict(seat_id=self.seats["F6"], price_id=self.other["prices"][0]["id"])])
        order = self.reserve(loser, "F5", "F6", show=self.other)
        self.assertEqual(order["total"], 600)
        cross = self.rows("SELECT showtime_id,status,order_id FROM showtime_seats WHERE "
                          "seat_id=? AND status='held' ORDER BY showtime_id", self.seats["F5"])
        self.assertEqual(len(cross), 2)
        self.evidence(before=before, simultaneous=statuses, after_failed_pair=after, cross_show=cross)

    def test_B03_lock_clock_boundary(self):
        first = self.reserve(self.a, "F5", "F6")
        prior = self.owners()
        self.assertEqual(self.rows("SELECT expires_at-created_at FROM orders"), [(300.0,)])
        self.now += 299.999
        self.reserve(self.b, "F5", expected=409)
        self.assertEqual(prior, self.owners())
        pending = threading.Event()
        connect = core.connection

        def traced_connect():
            conn = connect()
            conn.set_trace_callback(lambda sql: pending.set() if sql == "BEGIN IMMEDIATE" else None)
            return conn

        with patch.object(core, "connection", traced_connect), ThreadPoolExecutor(1) as pool:
            self.sql.execute("BEGIN IMMEDIATE")
            try:
                future = pool.submit(self.reserve, self.b, "F5", "F6")
                self.assertTrue(pending.wait(timeout=3))
                self.assertFalse(future.done())
                self.now = START + 300
            finally:
                self.sql.commit()
            second = future.result(timeout=5)
        self.assertEqual(first["expires_at"], second["created_at"])
        taken = self.owners()
        self.assertEqual(taken, [(x, "held", second["id"]) for x in ("F5", "F6")])
        for suffix, data in (("pay", {"success": True}), ("cancel", {})):
            error = self.api(self.a, "POST", f"/orders/{first['id']}/{suffix}", 409, **data)
            self.assertEqual(error["error"]["code"], "order_expired")
        self.api(self.a, "GET", self.map_path)
        self.assertEqual(taken, self.owners())
        self.assertEqual(self.rows("SELECT count(*) FROM payments"), [(0,)])
        self.evidence(t299_999=prior, t300=taken, after_old_pay_cancel_clean=self.owners(),
                      orders=self.rows("SELECT id,status,created_at,expires_at FROM orders ORDER BY id"))

    def test_B04_releases(self):
        events = []
        for action, status, payload in (("cancel", "cancelled", {}), ("pay", "failed", {"success": False})):
            order = self.reserve(self.a, "F5", "F6")
            before = self.owners()
            url = f"/orders/{order['id']}/{action}"
            for _ in range(2):
                self.assertEqual(self.api(self.a, "POST", url, **payload)["order"]["status"], status)
            self.assertEqual(self.owners(), [(x, "available", None) for x in ("F5", "F6")])
            events.append([action, before, self.owners()])
        order = self.reserve(self.b, "F5")
        self.now += 300
        self.api(self.b, "POST", f"/orders/{order['id']}/pay", 409, success=True)
        self.assertEqual(self.owners()[0][1], "available")
        self.assertEqual(self.rows("SELECT status FROM payments"), [("failed",)])
        self.assertEqual(self.rows("SELECT count(*) FROM tickets"), [(0,)])
        self.evidence(releases=events, late_pay=self.owners(), payments=self.rows("SELECT status FROM payments"))

    def test_B04_paid_qr_price(self):
        order = self.reserve(self.a, "F5", "F6")
        before = self.owners()
        self.api(self.staff, "PATCH", f"/admin/ticket_prices/{self.price}", amount=350)
        url = f"/orders/{order['id']}/pay"
        paid = self.api(self.a, "POST", url, success=True)["order"]
        self.assertEqual(self.api(self.a, "POST", url, success=True)["order"], paid)
        self.api(self.a, "POST", url, 409, success=False)
        self.api(self.a, "POST", f"/orders/{order['id']}/cancel", 409)
        self.assertEqual(self.rows("SELECT amount,status FROM payments"), [(600, "success")])
        self.assertEqual(self.rows("SELECT unit_price FROM order_items"), [(300,), (300,)])
        self.assertEqual(self.reserve(self.b, "F7")["total"], 350)
        self.assertEqual(self.api(self.a, "GET", "/orders")["orders"][0]["total"], 600)
        tickets = [item["ticket"] for item in paid["items"]]
        self.assertEqual(len(set(t["token"] for t in tickets)), 2)
        for ticket in tickets:
            prefix, raw = ticket["qr"].split(",")
            self.assertEqual(prefix, "data:image/svg+xml;base64")
            self.assertTrue(ET.fromstring(base64.b64decode(raw)).find("{*}path").get("d"))
            self.api(self.a, "POST", "/tickets/redeem", 403, token=ticket["token"])
            self.api(self.staff, "POST", "/tickets/redeem", token=ticket["token"])
            self.api(self.staff, "POST", "/tickets/redeem", 409, token=ticket["token"])
        stats = self.api(self.staff, "GET", "/admin/stats")
        self.assertEqual([stats[k] for k in ("revenue", "paid_orders", "sold_seats", "redeemed")],
                         [600, 1, 2, 2])
        self.evidence(before=before, after=self.owners(), stats=stats,
                      payments=self.rows("SELECT amount,status FROM payments"),
                      prices=self.rows("SELECT unit_price FROM order_items ORDER BY id"))

    def test_B05_roles_sessions(self):
        anonymous = self.app.test_client()
        self.api(anonymous, "GET", "/orders", 401)
        self.api(anonymous, "POST", "/auth/register", 400, username="eve", role="admin", password=self.secret)
        self.api(anonymous, "POST", "/auth/register", 409, username="ALICE", password=self.secret)
        self.api(anonymous, "POST", "/auth/login", 401, username="alice", password=secrets.token_urlsafe())
        order = self.reserve(self.a, "F5")
        path = f"/orders/{order['id']}"
        self.api(self.b, "GET", path, 403)
        self.api(self.b, "POST", path + "/cancel", 403)
        self.api(self.b, "POST", path + "/pay", 403, success=True)
        self.assertEqual(self.api(self.b, "GET", "/orders")["orders"], [])
        for method, url in (("GET", "stats"), ("POST", "import"), ("GET", "records/users"),
                            ("POST", "movies"), ("DELETE", "movies/1"), ("POST", "reset")):
            self.api(self.a, method, "/admin/" + url, 403)
        tag = self.api(self.a, "GET", "/auth/me")["session_tag"]
        self.api(self.a, "POST", "/auth/logout", session_tag=tag)
        self.api(self.a, "GET", "/auth/me", 401)
        alice = self.api(self.a, "POST", "/auth/login", username="alice", password=self.secret)["user"]
        self.assertEqual(self.api(self.a, "GET", path)["order"], order)
        member = f"/admin/users/{alice['id']}"
        self.api(self.staff, "PATCH", member, 400, role="admin")
        self.api(self.staff, "PATCH", member, active=0)
        self.api(self.a, "GET", "/auth/me", 401)
        self.api(self.staff, "PATCH", member, active=1)
        self.api(self.a, "GET", "/auth/me", 401)
        self.assertEqual(self.rows("SELECT count(*) FROM sessions"), [(2,)])
        self.evidence(anonymous=401, other_order=403, admin_denials=6, revoked_session=401,
                      seat_owner=self.owners(), roles=self.rows("SELECT id,role,active FROM users ORDER BY id"))

    def test_B05_crud_records_audit(self):
        def add(table, **data):
            return self.api(self.staff, "POST", "/admin/" + table, 201, **data)["item"]["id"]

        cinema = add("cinemas", name="模擬館")
        movie = add("movies", title="模擬片", duration_minutes=90)
        hall = add("auditoriums", cinema_id=cinema, name="一廳", layout=[["X1", None, "X2"]])
        sid = add("showtimes", cinema_id=cinema, movie_id=movie, auditorium_id=hall,
                  version="2D", starts_at="2026-12-18T12:00:00Z")
        price = add("ticket_prices", showtime_id=sid, name="adult", amount=99)
        self.api(self.staff, "PATCH", f"/admin/movies/{movie}", title="更新")
        self.assertEqual(self.api(self.staff, "GET", f"/admin/movies/{movie}")["item"]["title"], "更新")
        seat = self.api(self.a, "GET", f"/showtimes/{sid}/seats")["seats"][0]["id"]
        order = self.api(self.a, "POST", "/orders", 201, showtime_id=sid,
                         items=[dict(seat_id=seat, price_id=price)])["order"]
        self.api(self.a, "POST", f"/orders/{order['id']}/pay", success=True)
        self.api(self.staff, "PATCH", f"/admin/showtimes/{sid}", 409, version="3D")
        self.api(self.staff, "DELETE", f"/admin/movies/{movie}")
        self.assertEqual(self.api(self.a, "GET", f"/showtimes?movie_id={movie}")["showtimes"], [])
        self.assertEqual(self.rows("SELECT title,active FROM movies WHERE id=?", movie), [("更新", 0)])
        self.api(self.staff, "GET", "/admin/records/sessions", 404)
        self.api(self.staff, "GET", "/admin/records/sqlite_master", 404)
        tables = self.rows("SELECT name FROM sqlite_master WHERE type='table' AND name NOT IN "
                           "('sessions','sqlite_sequence')")
        for (table,) in tables:
            page = self.api(self.staff, "GET", "/admin/records/" + table + "?limit=2")
            self.assertEqual(page["total"], self.rows(f"SELECT count(*) FROM {table}")[0][0])
            self.assertLessEqual(len(page["items"]), 2)
            for item in page["items"]:
                self.assertFalse(set(item) & {"password_hash", "token", "digest"})
        actions = self.rows("SELECT action FROM audit_logs WHERE action LIKE 'admin.%' ORDER BY id")
        self.assertIn(("admin.movies.delete",), actions)
        self.assertNotIn(self.secret, str(self.rows("SELECT detail FROM audit_logs")))
        self.evidence(tables=len(tables), audit=actions, deleted_movie=self.rows(
            "SELECT title,active FROM movies WHERE id=?", movie))

    def state(self):
        tables = ("seat_snapshots", "showtime_seats", "orders", "order_items", "payments", "tickets",
                  "ticket_prices")
        return {t: hashlib.sha256(repr(self.rows(f"SELECT * FROM {t} ORDER BY rowid")).encode()).hexdigest()
                for t in tables}

    def test_B06_reimport_and_reset(self):
        held = self.reserve(self.b, "F6")
        order = self.reserve(self.a, "F5")
        self.api(self.a, "POST", f"/orders/{order['id']}/pay", success=True)
        self.api(self.staff, "PATCH", f"/admin/ticket_prices/{self.price}", amount=360)
        before = self.state()
        catalog = json.loads(self.catalog.read_bytes())
        for show in catalog["showtimes"]:
            show["unavailable"] = ["F5", "F6"]
            show["prices"]["adult"] = 500
        self.catalog.write_text(json.dumps(catalog))
        result = self.api(self.staff, "POST", "/admin/import")
        self.assertFalse(any(result["added"].values()))
        after = self.state()
        self.assertEqual(before, after)
        self.assertEqual(self.owners(), [("F5", "sold", order["id"]), ("F6", "held", held["id"])])
        self.api(self.staff, "POST", "/admin/reset", 403, confirm="RESET DEMO")
        self.app.config["DEMO"] = True
        self.api(self.staff, "POST", "/admin/reset", 400, confirm="no")
        catalog["showtimes"][-1]["unavailable"] = ["UNKNOWN"]
        self.catalog.write_text(json.dumps(catalog))
        self.api(self.staff, "POST", "/admin/reset", 400, confirm="RESET DEMO")
        self.assertEqual(before, self.state())
        self.catalog.write_bytes(SOURCE.read_bytes())
        self.api(self.staff, "POST", "/admin/reset", confirm="RESET DEMO")
        actual = [self.rows(f"SELECT count(*) FROM {name}")[0][0]
                  for name in ("users", "orders", "payments", "tickets", "showtimes", "showtime_seats")]
        self.assertEqual(actual, [3, 0, 0, 0, 42, 3360])
        self.assertEqual(self.rows("SELECT count(*) FROM showtime_seats WHERE status='unavailable'"), [(112,)])
        self.api(self.a, "POST", f"/orders/{order['id']}/pay", 404, success=True)
        self.evidence(before=before, after=after, reset_counts=actual,
                      imports=self.rows("SELECT status FROM import_logs ORDER BY id"))

    def test_B06_first_success_and_missing_id(self):
        payload = json.loads(self.catalog.read_bytes())
        show = payload["showtimes"][0]
        original = show.pop("id")
        show.update(starts_at="2026-12-24T19:30:00+08:00", seat_status="read_failed",
                    price_status="unpublished", unavailable=None, prices=None)
        payload["showtimes"] = [show]
        self.catalog.write_text(json.dumps(payload))
        self.api(self.staff, "POST", "/admin/import")
        path = "/showtimes?date=2026-12-24"
        pending = self.api(self.a, "GET", path)["showtimes"][0]
        self.assertFalse(pending["bookable"])
        self.api(self.a, "GET", f"/showtimes/{pending['id']}/seats", 409)
        show.update(id=original + "-new", seat_status="ok", price_status="ok", unavailable=["A1"],
                    prices={"adult": 300})
        self.catalog.write_text(json.dumps(payload))
        self.api(self.staff, "POST", "/admin/import")
        show.pop("id")
        self.catalog.write_text(json.dumps(payload))
        self.api(self.staff, "POST", "/admin/import")
        ready = self.api(self.a, "GET", path)["showtimes"]
        self.assertEqual(len(ready), 1)
        self.assertTrue(ready[0]["bookable"])
        self.assertEqual(ready[0]["id"], pending["id"])
        self.assertEqual(ready[0]["available"], 79)
        self.evidence(before=pending, after=ready[0])

    def test_B04_concurrent_payment_and_redemption(self):
        other = create_app(self.config)
        buyer, gate = other.test_client(), other.test_client()
        self.api(buyer, "POST", "/auth/login", username="alice", password=self.secret)
        self.api(gate, "POST", "/auth/login", username="operator", password=self.secret)
        order = self.reserve(self.a, "F5")

        def simultaneous(clients, path, data):
            barrier = threading.Barrier(2)

            def submit(client):
                barrier.wait(timeout=5)
                return client.post("/api" + path, json=data)

            with ThreadPoolExecutor(2) as pool:
                return list(pool.map(submit, clients))

        payments = simultaneous((buyer, self.a), f"/orders/{order['id']}/pay", {"success": True})
        self.assertEqual([r.status_code for r in payments], [200, 200])
        tokens = {r.json["order"]["items"][0]["ticket"]["token"] for r in payments}
        self.assertEqual(len(tokens), 1)
        checks = simultaneous((self.staff, gate), "/tickets/redeem", {"token": tokens.pop()})
        self.assertEqual(sorted(r.status_code for r in checks), [200, 409])
        counts = self.rows("SELECT (SELECT count(*) FROM payments),count(*),count(redeemed_at) FROM tickets")
        self.assertEqual(counts, [(1, 1, 1)])
        self.evidence(payment=[r.status_code for r in payments], redemption=[r.status_code for r in checks],
                      payments_tickets_redeemed=counts)

    def test_B06_restart_sync(self):
        order = self.reserve(self.a, "F5")
        before = self.state()
        other = create_app(self.config).test_client()
        self.assertEqual(self.state(), before)
        self.api(other, "POST", "/auth/login", username="bob", password=self.secret)
        self.assertEqual(self.rows("SELECT count(*) FROM import_logs"), [(1,)])

        def visible(client):
            seat = next(s for s in self.api(client, "GET", self.map_path)["seats"] if s["label"] == "F5")
            self.assertEqual(set(seat), {"id", "label", "status", "mine"})
            return seat["status"], seat["mine"]

        self.assertEqual(visible(self.a), ("held", True))
        self.assertEqual(visible(other), ("held", False))
        self.now += 2
        self.api(self.a, "POST", f"/orders/{order['id']}/cancel")
        self.assertEqual(visible(other), ("available", False))
        self.now = START + 12 * 3600
        self.api(other, "GET", "/auth/me", 401)
        self.evidence(restart="unchanged", bootstrap_count=1, t0="held", t2="available", session_12h=401)

    def test_B02_F8_single_race(self):
        def owners():
            return self.rows("""SELECT st.external_id,s.label,ss.status,ss.order_id,o.user_id
                                FROM showtime_seats ss JOIN seats s ON ss.seat_id=s.id
                                JOIN showtimes st ON st.id=ss.showtime_id
                                LEFT JOIN orders o ON o.id=ss.order_id
                                WHERE s.label='F8' AND ss.showtime_id IN (?,?) ORDER BY st.id""",
                             self.sid, self.other["id"])

        before = owners()
        self.assertEqual(before[-1], ("sim-15-1-20261217-1930", "F8", "available", None, None))
        barrier = threading.Barrier(2)
        payload = dict(showtime_id=self.sid, items=[dict(seat_id=self.seats["F8"], price_id=self.price)])

        def submit(client):
            barrier.wait(timeout=5)
            resp = client.post("/api/orders", json=payload)
            return (resp.status_code, resp.json)

        with ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(submit, (self.a, self.b)))
        codes = [r[0] for r in replies]
        self.assertEqual(sorted(codes), [201, 409])
        winner, loser = codes.index(201), codes.index(409)
        self.assertEqual(replies[loser][1]["error"]["code"], "seat_unavailable")
        taken = owners()
        self.assertEqual(taken[-1][2:], ("held", replies[winner][1]["order"]["id"], winner + 1))
        self.assertEqual(self.rows("SELECT count(*) FROM order_items"), [(1,)])
        cross = self.reserve((self.a, self.b)[loser], "F8", show=self.other)
        self.assertEqual(owners()[0][2:], ("held", cross["id"], loser + 1))
        self.evidence(before=before, request=payload, A=replies[0], B=replies[1],
                      after_race=taken, after_cross=owners())

    def test_B02_F5_F6_pair(self):
        self.assertEqual(self.rows("SELECT external_id FROM showtimes WHERE id=?", self.sid),
                         [("sim-15-1-20261217-1930",)])
        before = self.owners()
        one = self.reserve(self.a, "F6")
        partial = self.owners()
        self.reserve(self.b, "F5", "F6", expected=409)
        self.assertEqual(self.owners(), partial)
        self.assertEqual(partial, [("F5", "available", None), ("F6", "held", one["id"])])
        self.assertEqual(self.rows("SELECT count(*) FROM orders"), [(1,)])
        self.api(self.a, "POST", f"/orders/{one['id']}/cancel")
        both = self.reserve(self.b, "F5", "F6")
        self.assertEqual(self.owners(), [(x, "held", both["id"]) for x in ("F5", "F6")])
        self.assertEqual(both["total"], 600)
        self.evidence(show="sim-15-1-20261217-1930", before=before, A_F6=one,
                      after_B_409=partial, after_A_cancel_B_201=both, final=self.owners())

    def test_B01_only_two_posters(self):
        allowed = {"/data/assets/sim-light.svg", "/data/assets/sim-tide.svg"}
        posters = self.api(self.a, "GET", "/movies")["movies"]
        self.assertEqual({m["poster"] for m in posters}, allowed)
        statuses = {}
        for path in sorted(allowed):
            with self.a.get(path) as response:
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.mimetype, "image/svg+xml")
                self.assertEqual(response.data, (ROOT / path[1:]).read_bytes())
                statuses[path] = response.status_code
        for path in ("/data/", "/data/catalog.json", "/data/sample.json", "/data/coverage.json",
                     "/data/source/15.html", "/data/reelax/listings.json", "/data/assets/",
                     "/data/assets/../catalog.json", "/data/assets/subdir/sim-light.svg"):
            statuses[path] = self.a.get(path).status_code
            self.assertEqual(statuses[path], 404)
        # Use real extra files under an isolated root, without changing the shared data.
        fixture = self.base / "data/assets"
        fixture.mkdir(parents=True)
        with patch("backend.posters.DATA_DIR", fixture.parent):
            for name in ("extra.svg", "notes.txt"):
                (fixture / name).write_text("private")
                path = "/data/assets/" + name
                with self.a.get(path) as response:
                    self.assertEqual(response.status_code, 404)
                    statuses[path] = response.status_code
        self.evidence(statuses=statuses)

    def test_B06_3d_paid_reimport(self):
        digest = "a035273805f095e25971cfbcd54aac07ff4c632c7d759aa781ec77b1dc853181"
        self.assertEqual(self.rows("SELECT digest FROM import_logs"), [(digest,)])
        shows = self.api(self.a, "GET", "/showtimes")["showtimes"]
        self.assertEqual(len(shows), 42)
        tide = [s for s in shows if s["title"] == "潮汐書店" and s["version"].startswith("3D")]
        self.assertEqual(len(tide), 14)
        charges = []
        for name, expected in (("大遠百", 340), ("FOCUS", 320)):
            screenings = [s for s in tide if name in s["cinema"]]
            self.assertEqual(len(screenings), 7)
            for show in screenings:
                self.assertEqual(show["surcharge"], 40)
                self.assertEqual([p["amount"] for p in show["prices"] if p["name"] == "adult"], [expected])
            show = next(s for s in screenings if s["starts_at"].startswith("2026-12-17"))
            price = next(p for p in show["prices"] if p["name"] == "adult")
            seats = self.api(self.a, "GET", f"/showtimes/{show['id']}/seats")["seats"]
            seat = next(s for s in seats if s["label"] == "F8" and s["status"] == "available")
            order = self.api(self.a, "POST", "/orders", 201, showtime_id=show["id"],
                             items=[dict(seat_id=seat["id"], price_id=price["id"])])["order"]
            paid = self.api(self.a, "POST", f"/orders/{order['id']}/pay", success=True)["order"]
            self.assertEqual((paid["status"], paid["total"]), ("paid", expected))
            charge = self.rows("""SELECT s.external_id,s.surcharge,p.amount,i.unit_price,o.total,t.amount,t.status
                                  FROM orders o JOIN showtimes s ON s.id=o.showtime_id
                                  JOIN order_items i ON i.order_id=o.id JOIN ticket_prices p ON p.id=i.price_id
                                  JOIN payments t ON t.order_id=o.id WHERE o.id=?""", order["id"])[0]
            self.assertEqual(charge[1:], (40, expected, expected, expected, expected, "success"))
            charges.append(charge)
        self.reserve(self.b, "F6")
        before = self.state()
        result = self.api(self.staff, "POST", "/admin/import")
        after = self.state()
        self.assertEqual(result["sha256"], digest)
        self.assertFalse(any(result["added"].values()))
        self.assertEqual(before, after)
        self.assertEqual(self.rows("SELECT count(*) FROM seat_snapshots"), [(42,)])
        self.assertEqual(self.rows("SELECT status,count(*) FROM orders GROUP BY status ORDER BY status"),
                         [("held", 1), ("paid", 2)])
        self.evidence(shows=len(shows), tide_3D=len(tide), payment_columns=[
            "external_id", "surcharge", "price", "unit_price", "total", "payment", "status"],
            paid=charges, before=before, reimport=result, after=after)

    def test_N1_posters_create_change_clear(self):
        path = "/admin/movies"
        names = ["assets/sim-light.svg", "assets/sim-tide.svg"]

        def check(movie, poster):
            self.assertEqual(movie["poster"], poster)
            public = self.api(self.b, "GET", "/movies")["movies"]
            url = next(row["poster"] for row in public if row["id"] == movie["id"])
            if not poster:
                self.assertIsNone(url)
                return
            self.assertEqual(url, "/data/" + poster)
            with self.b.get(url) as response:
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.data, (ROOT / "data" / poster).read_bytes())

        for index, name in enumerate(names):
            item = self.api(self.staff, "POST", path, 201, title="測試", poster=name)["item"]
            check(item, name)
            edit = f"{path}/{item['id']}"
            changed = names[1 - index]
            check(self.api(self.staff, "PATCH", edit, poster=changed)["item"], changed)
            check(self.api(self.staff, "PATCH", edit, title="新片名")["item"], changed)
        check(self.api(self.staff, "POST", path, 201, title="省略")["item"], None)
        for empty in (None, "", "  "):
            check(self.api(self.staff, "POST", path, 201, title="留空", poster=empty)["item"], None)
            self.api(self.staff, "PATCH", edit, poster=names[0])
            check(self.api(self.staff, "PATCH", edit, poster=empty)["item"], None)
        self.evidence(delivered=names, create=201, change=200, public_get=200,
                      omitted_on_patch="retained", cleared="null")

    def test_N1_invalid_posters_atomic(self):
        path = "/admin/movies"
        original = self.rows("SELECT * FROM movies ORDER BY id")
        audit_count = self.rows("SELECT count(*) FROM audit_logs")
        rejected = ["assets/sim-third.svg", "assets/sim-light.png", "assets/Sim-Light.svg",
                    "assets/sim-light.svg ", "/data/assets/sim-light.svg", "assets/../catalog.json",
                    "https://example.invalid/poster.svg", "assets/sim-light.svg?x", False, 1, [], {}]
        for value in rejected:
            for method, target in (("POST", path), ("PATCH", path + "/1")):
                error = self.api(self.staff, method, target, 400, title="不得寫入", poster=value)
                self.assertEqual(error["error"]["code"], "invalid_field")
                self.assertEqual(self.rows("SELECT * FROM movies ORDER BY id"), original)
        self.assertEqual(self.rows("SELECT count(*) FROM audit_logs"), audit_count)
        self.assertEqual(self.api(self.a, "GET", "/movies?q=不得寫入")["movies"], [])
        self.assertEqual(self.a.get("/data/assets/sim-third.svg").status_code, 404)
        self.evidence(T10_g_list=rejected[0], invalid_count=len(rejected), POST=400, PATCH=400,
                      error="invalid_field", movie_rows_unchanged=True, audit_unchanged=True)

    def test_N1_legacy_import_and_missing_asset(self):
        legacy = "assets/sim-third.svg"
        self.sql.execute("INSERT INTO movies(title,poster) VALUES(?,?)", ("舊片", legacy))
        batch = json.loads(self.catalog.read_bytes())
        batch["movies"].append(dict(id="sim-new", title="新匯入", duration_minutes=90,
                                    poster="assets/absent.svg"))
        self.catalog.write_text(json.dumps(batch))
        result = self.api(self.staff, "POST", "/admin/import")
        self.assertEqual(result["added"]["movies"], 1)

        def public():
            return {m["title"]: m["poster"] for m in self.api(self.b, "GET", "/movies")["movies"]}

        def stored():
            return dict(self.rows("SELECT title,poster FROM movies"))

        expected = {"逆光航線": "assets/sim-light.svg", "潮汐書店": "assets/sim-tide.svg",
                    "舊片": legacy, "新匯入": "assets/absent.svg"}
        self.assertEqual(stored(), expected)
        ready = public()
        self.assertIsNone(ready["舊片"])
        self.assertIsNone(ready["新匯入"])
        fixture = self.base / "data"
        (fixture / "assets").mkdir(parents=True)
        (fixture / legacy).write_text("not published")
        (fixture / "assets/sim-tide.svg").write_bytes((ROOT / "data/assets/sim-tide.svg").read_bytes())
        with patch("backend.posters.DATA_DIR", fixture):
            missing = public()
            self.assertEqual(missing, {**ready, "逆光航線": None})
            self.assertIsNone(missing["舊片"])
            for name in (legacy, "assets/sim-light.svg"):
                self.assertEqual(self.b.get("/data/" + name).status_code, 404)
                self.api(self.staff, "POST", "/admin/movies", 400, title="不新增", poster=name)
                self.api(self.staff, "PATCH", "/admin/movies/1", 400, title="不修改", poster=name)
            self.assertEqual(stored(), expected)
        self.assertEqual(public(), ready)
        self.api(self.staff, "POST", "/admin/import")
        self.assertEqual(stored(), expected)
        self.evidence(stored_after_reimport=stored(), public=ready, missing=missing, restored=public())

    def test_B06_F8_held_sold_restart(self):
        show = "sim-15-1-20261217-1930"
        self.assertEqual(self.rows("SELECT external_id FROM showtimes WHERE id=?", self.sid), [(show,)])
        order = self.reserve(self.a, "F8")
        self.assertEqual(order["status"], "held")
        self.assertEqual([item["label"] for item in order["items"]], ["F8"])
        self.assertIsNone(order["items"][0]["ticket"])

        def observe(owner, other, staff, status):
            sold = int(status == "sold")
            views = {}
            for name, client, mine in (("alice", owner, True), ("bob", other, False)):
                seats = self.api(client, "GET", self.map_path)["seats"]
                seat, = [s for s in seats if s["label"] == "F8"]
                self.assertEqual(seat["status"], status)
                self.assertIs(seat["mine"], mine)
                views[name] = {"status": seat["status"], "mine": seat["mine"]}

            records = self.rows("""
                SELECT ss.status, ss.order_id, u.username, o.status, count(t.id)
                FROM showtime_seats ss JOIN orders o ON ss.order_id=o.id
                JOIN users u ON u.id=o.user_id
                JOIN order_items i ON i.order_id=o.id AND i.seat_id=ss.seat_id
                LEFT JOIN tickets t ON t.item_id=i.id
                WHERE ss.showtime_id=? AND ss.seat_id=?
                GROUP BY ss.status, ss.order_id, u.username, o.status
            """, self.sid, self.seats["F8"])
            self.assertEqual(records, [(status, order["id"], "alice", "paid" if sold else "held", sold)])
            stats = self.api(staff, "GET", "/admin/stats")
            counts = {k: stats[k] for k in ("held_seats", "sold_seats", "paid_orders", "tickets")}
            self.assertEqual(counts, dict(held_seats=1-sold, sold_seats=sold, paid_orders=sold, tickets=sold))
            return dict(api=views, sqlite=records, stats=counts)

        held = observe(self.a, self.b, self.staff, "held")
        paid = self.api(self.a, "POST", f"/orders/{order['id']}/pay", success=True)["order"]
        self.assertEqual(paid["status"], "paid")
        self.assertIsNotNone(paid["items"][0]["ticket"])
        sold = observe(self.a, self.b, self.staff, "sold")

        rebuilt = create_app(self.config)
        clients = [rebuilt.test_client() for _ in range(3)]
        for client, name in zip(clients, ("alice", "bob", "operator")):
            self.api(client, "POST", "/auth/login", username=name, password=self.secret)
        restarted = observe(*clients, status="sold")
        self.assertEqual(restarted, sold)
        self.evidence(show=show, seat="F8", held=held, sold=sold, after_login=restarted)

    def test_B01_frontend_public_files(self):
        public = """index.html admin.html assets/hero.jpg
            css/admin.css css/app.css css/base.css css/history.css css/ticket.css css/tokens.css
            js/admin.js js/api.js js/app.js js/history.js js/seatmap.js js/ticket.js js/util.js""".split()
        private = """.dev/test.db .dev/server.log .dev/admin.sh tools/race_test.py
            evidence/race-api.txt SHA256SUMS draft.html assets/private.jpg css/draft.css
            js/private.js js/app.js.map db.sqlite db.sqlite-wal db.sqlite-shm db.sqlite-journal
            data/catalog.json backend/app.py api/unpublished.json""".split()
        front = self.base / "frontend"
        for name in public + private:
            path = front / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name, encoding="utf-8")
        client = create_app(dict(self.config, FRONTEND=front)).test_client()
        for name in public + [""]:
            with client.get("/" + name) as response:
                self.assertEqual(response.status_code, 200, name)
                self.assertEqual(response.data.decode(), name or "index.html")
        for name in private:
            for method in ("GET", "HEAD"):
                with client.open("/" + name, method=method) as response:
                    self.assertEqual(response.status_code, 404, (name, method))
        (front / "index.html").unlink()
        self.assertEqual(client.get("/").status_code, 404)
        self.evidence(public_get=len(public)+1, private_get_head_404=len(private)*2, missing=404)

    def test_B01_database_outside_public_roots(self):
        front = self.base / "site"
        (front / ".dev").mkdir(parents=True)
        old = front / ".dev/test.db"
        old.write_bytes(b"fixture")
        new = front / "app.sqlite"
        cases = [old, new]
        alias = self.base / "SITE"
        if alias.exists() and alias.samefile(front):
            cases.append(alias / "case.sqlite")
        with patch("backend.app.connection") as connect:
            for path in cases:
                with self.assertRaisesRegex(ValueError, "CINEPASS_DB"):
                    create_app(dict(self.config, DATABASE=path, FRONTEND=front))
            connect.assert_not_called()
        self.assertEqual(old.read_bytes(), b"fixture")
        self.assertEqual(list(front.iterdir()), [front / ".dev"])
        second = self.base / "site-test.sqlite"
        client = create_app(dict(self.config, DATABASE=second, FRONTEND=front)).test_client()
        self.assertEqual(client.get("/health").status_code, 200)
        self.api(client, "POST", "/auth/login", 401, username="alice", password=self.secret)
        self.assertEqual(self.api(self.a, "GET", "/auth/me")["user"]["username"], "alice")
        self.evidence(rejected_before_connect=len(cases), old_unchanged=True, separate_login=401)

    def test_R1_reimport_keeps_admin_showtime_edits(self):
        shows = self.api(self.a, "GET", "/showtimes?date=2026-12-18")["showtimes"]
        hall = [s for s in shows if s["auditorium_id"] == self.show["auditorium_id"]]
        moved, occupied = hall[0], hall[1]
        other_movie = next(s["movie_id"] for s in self.api(self.a, "GET", "/showtimes")["showtimes"]
                           if s["movie_id"] != hall[2]["movie_id"])
        path = "/admin/showtimes/"
        # RC2 accepted a collision. A legal edit must still survive both reimports.
        error = self.api(self.staff, "PATCH", path + str(moved["id"]), 409,
                         starts_at=occupied["starts_at"])["error"]
        self.assertEqual(error["code"], "showtime_conflict")
        self.assertEqual(self.rows("SELECT starts_at FROM showtimes WHERE id=?", moved["id"]),
                         [(moved["starts_at"],)])
        free = "2026-12-18T23:30:00+08:00"
        changed = self.api(self.staff, "PATCH", path + str(moved["id"]), starts_at=free)
        self.assertEqual(changed["item"]["starts_at"], free)
        self.api(self.staff, "PATCH", path + str(hall[2]["id"]), version="手動版本", movie_id=other_movie)
        query = "SELECT * FROM showtimes ORDER BY id"
        before, state = self.rows(query), self.state()
        for _ in range(2):
            added = self.api(self.staff, "POST", "/admin/import")["added"]
            self.assertFalse(any(added.values()))
        self.assertEqual((self.rows(query), self.state()), (before, state))
        self.assertEqual(len(before), 42)
        # A changed catalog must not silently rewrite or skip a show nobody edited.
        payload = json.loads(self.catalog.read_bytes())
        for key, value in (("starts_at", "2026-12-22T23:30:00+08:00"), ("version", "衝突版本")):
            bad = json.loads(json.dumps(payload))
            next(s for s in bad["showtimes"] if s["id"] == "sim-15-1-20261217-1930")[key] = value
            self.catalog.write_text(json.dumps(bad))
            error = self.api(self.staff, "POST", "/admin/import", 400)["error"]["code"]
            self.assertEqual(error, "invalid_catalog")
            self.assertEqual((self.rows(query), self.state()), (before, state))
        self.evidence(edited=[moved["id"], hall[2]["id"]], shows=len(before), added=0,
                      occupied=409, legal_move=free, unedited_conflict="400 invalid_catalog, unchanged")

    def _legacy_overlap(self, active=1):
        # Simulate an old database, including an equivalent non-local time spelling.
        self.sql.execute("UPDATE showtimes SET starts_at=?,active=?,source='legacy' WHERE id=?",
                         ("2026-12-17T11:30:00.000+00:00", active, self.other["id"]))
        state = self.state()
        create_app(self.config)
        self.assertEqual(self.state(), state)
        return state

    def _slot_error(self, client, method, path, **fields):
        error = self.api(client, method, path, 409, **fields)["error"]
        self.assertEqual(error["code"], "showtime_conflict")
        self.assertIn("影廳", error["message"])

    def test_RC2_legacy_duplicates_close_both_until_fixed(self):
        state = self._legacy_overlap()
        ids = {self.sid, self.other["id"]}
        shows = self.api(self.a, "GET", "/showtimes")["showtimes"]
        self.assertEqual({s["id"]: s["bookable"] for s in shows if s["id"] in ids},
                         dict.fromkeys(ids, False))
        for show in (self.show, self.other):
            self._slot_error(self.a, "GET", f"/showtimes/{show['id']}/seats")
            self._slot_error(self.a, "POST", "/orders", showtime_id=show["id"],
                             items=[dict(seat_id=self.seats["F8"], price_id=show["prices"][0]["id"])])
        self.assertEqual(state, self.state())
        self.api(self.staff, "DELETE", f"/admin/showtimes/{self.other['id']}")
        order = self.reserve(self.a, "F8")
        self.evidence(conflict=sorted(ids), bookable=False, seats=409, reserve=409,
                      after_disable=order["status"])

    def test_RC2_legacy_disabled_paid_vs_live_hold(self):
        sold = self.reserve(self.a, "F8", show=self.other)
        paid_url = f"/orders/{sold['id']}/pay"
        self.api(self.a, "POST", paid_url, success=True)
        held = self.reserve(self.b, "F7", "F8")
        state = self._legacy_overlap(active=0)
        shows = self.api(self.a, "GET", "/showtimes?date=2026-12-17")["showtimes"]
        self.assertEqual([s["bookable"] for s in shows if s["id"] == self.sid], [False])
        self._slot_error(self.b, "POST", f"/orders/{held['id']}/pay", success=True)
        self._slot_error(self.b, "POST", "/orders", showtime_id=self.sid,
                         items=[dict(seat_id=self.seats["F8"], price_id=self.price)])
        self._slot_error(self.staff, "POST", "/admin/import")
        self.assertEqual(self.api(self.a, "POST", paid_url, success=True)["order"]["status"], "paid")
        self.assertEqual(self.state(), state)
        self.assertEqual(self.rows("SELECT count(*) FROM tickets"), [(1,)])
        self.api(self.b, "POST", f"/orders/{held['id']}/cancel")
        self.evidence(disabled_paid=sold["id"], blocked_payment=held["id"], unchanged=True,
                      reimport=409, tickets=1, cancel=200)

    def test_RC2_legacy_two_holds_decline_then_pay(self):
        first = self.reserve(self.a, "F8")
        second = self.reserve(self.b, "F8", show=self.other)
        state = self._legacy_overlap(active=0)
        for client, order in ((self.a, first), (self.b, second)):
            self._slot_error(client, "POST", f"/orders/{order['id']}/pay", success=True)
        self.assertEqual(state, self.state())
        self.api(self.b, "POST", f"/orders/{second['id']}/pay", success=False)
        self.api(self.a, "POST", f"/orders/{first['id']}/pay", success=True)
        self.assertEqual(self.rows("SELECT status FROM orders ORDER BY id"), [("paid",), ("failed",)])
        self.assertEqual(self.rows("SELECT count(*) FROM tickets"), [(1,)])
        self.evidence(pay_conflicts=2, after_release=["paid", "failed"], tickets=1)

    def test_RC2_legacy_duplicate_tickets_preserved(self):
        for client, show in ((self.a, self.show), (self.b, self.other)):
            order = self.reserve(client, "F8", show=show)
            self.api(client, "POST", f"/orders/{order['id']}/pay", success=True)
        state = self._legacy_overlap()
        self._slot_error(self.staff, "POST", "/admin/import")
        self.api(self.staff, "DELETE", f"/admin/showtimes/{self.other['id']}")
        self._slot_error(self.a, "POST", "/orders", showtime_id=self.sid,
                         items=[dict(seat_id=self.seats["F7"], price_id=self.price)])
        for client in (self.a, self.b):
            history = self.api(client, "GET", "/orders")["orders"]
            self.assertEqual(len(history), 1)
            self.assertIsNotNone(history[0]["items"][0]["ticket"])
        self.assertEqual(state, self.state())
        self.evidence(old_tickets=2, retained=2, new_sale=409, seven_tables_unchanged=True)

    def test_RC2_import_conflict_rolls_back_batch(self):
        free = "2026-12-23T19:30:00+08:00"
        fields = {key: self.show[key] for key in ("cinema_id", "auditorium_id", "movie_id", "version")}
        manual = self.api(self.staff, "POST", "/admin/showtimes", 201, starts_at=free, **fields)["item"]
        payload = json.loads(self.catalog.read_bytes())
        original = next(s for s in payload["showtimes"] if s["id"] == "sim-15-1-20261217-1930")
        payload["showtimes"] = [dict(original, id="sim-new", starts_at="2026-12-24T11:30:00Z"),
                                dict(original, id="sim-collision", starts_at="2026-12-23T11:30:00Z")]
        self.catalog.write_text(json.dumps(payload))
        state = self.state()
        before = self.rows("SELECT * FROM showtimes ORDER BY id")
        self._slot_error(self.staff, "POST", "/admin/import")
        self.assertEqual((self.rows("SELECT * FROM showtimes ORDER BY id"), self.state()), (before, state))
        self.assertEqual(self.rows("SELECT status,detail FROM import_logs ORDER BY id DESC LIMIT 1"),
                         [("failed", "showtime_conflict")])
        self.api(self.staff, "DELETE", f"/admin/showtimes/{manual['id']}")
        added = self.api(self.staff, "POST", "/admin/import")["added"]
        self.assertEqual(added["showtimes"], 2)
        self.evidence(import_conflict=409, batch_rolled_back=True, after_disable=added)

    def test_RC2_concurrent_create_move_activate_import(self):
        local = "2026-12-23T19:30:00+08:00"
        fields = {key: self.show[key] for key in ("cinema_id", "auditorium_id", "movie_id", "version")}
        inactive = self.api(self.staff, "POST", "/admin/showtimes", 201, **fields,
                            active=0, starts_at=local)["item"]["id"]
        catalog = json.loads(self.catalog.read_bytes())
        original = next(s for s in catalog["showtimes"] if s["id"] == "sim-15-1-20261217-1930")
        catalog["showtimes"] = [dict(original, id="sim-race", starts_at="2026-12-23T11:30:00Z")]
        self.catalog.write_text(json.dumps(catalog))
        requests = [
            ("POST", "/showtimes", dict(fields, starts_at="2026-12-23T11:30:00.000Z")),
            ("PATCH", f"/showtimes/{self.sid}", dict(starts_at="2026-12-23T12:30:00+01:00")),
            ("PATCH", f"/showtimes/{inactive}", dict(active=1)),
            ("POST", "/import", {}),
        ]
        clients = [self.app.test_client() for _ in requests]
        for client in clients:
            self.api(client, "POST", "/auth/login", username="operator", password=self.secret)
        gate = threading.Barrier(len(requests))

        def attempt(client, spec):
            method, path, data = spec
            gate.wait(timeout=5)
            response = client.open("/api/admin" + path, method=method, json=data)
            if response.status_code == 409:
                self.assertEqual(response.json["error"]["code"], "showtime_conflict")
            return response.status_code

        with ThreadPoolExecutor(len(requests)) as pool:
            codes = list(pool.map(attempt, clients, requests))
        self.assertEqual(codes.count(409), 3)
        self.assertEqual(sum(c in (200, 201) for c in codes), 1)
        active = self.rows("SELECT id FROM showtimes WHERE auditorium_id=? AND starts_at=? AND active",
                           self.show["auditorium_id"], local)
        self.assertEqual(len(active), 1)
        self.assertEqual(self.rows("SELECT count(*) FROM seat_snapshots WHERE showtime_id=?",
                                   active[0][0]), [(1,)])
        self.evidence(create_move_activate_import=codes, active=active)

    def test_RC2_import_preserves_inactive_replacement(self):
        self.api(self.staff, "DELETE", f"/admin/showtimes/{self.sid}")
        fields = {key: self.show[key] for key in
                  ("cinema_id", "auditorium_id", "movie_id", "version", "starts_at")}
        new = self.api(self.staff, "POST", "/admin/showtimes", 201, **fields)["item"]
        state = self.state()
        result = self.api(self.staff, "POST", "/admin/import")
        self.assertFalse(any(result["added"].values()))
        self.assertEqual(self.state(), state)
        self.assertEqual(self.rows("SELECT id,active FROM showtimes WHERE id IN (?,?) ORDER BY id",
                                   self.sid, new["id"]), [(self.sid, 0), (new["id"], 1)])
        self.evidence(inactive=self.sid, replacement=new["id"], added=0)

    def test_R2_deep_json_is_bad_request(self):
        self.app.config.update(TESTING=False, PROPAGATE_EXCEPTIONS=False)
        before = self.state()
        raw, codes = "[" * 100000 + "]" * 100000, []
        for client, path in ((self.app.test_client(), "/auth/login"), (self.a, "/orders"),
                             (self.staff, "/admin/movies")):
            response = client.post("/api" + path, data=raw, content_type="application/json")
            codes.append((response.status_code, response.json["error"]["code"]))
        self.assertEqual(codes, [(400, "invalid_json")] * 3)
        self.assertEqual(self.state(), before)
        self.evidence(depth=100000, responses=codes)
