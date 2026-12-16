"""DB01. Compare business rows before and after each hall-name operation."""
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

from . import test_backend
import hashlib


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


HALLS = "/admin/auditoriums"
IMPORT = "/admin/import"
CONFLICT = (409, "auditorium_conflict")
NAME = "模擬一廳"


class HallNames(unittest.TestCase):
    api = test_backend.CinePass.api
    rows = test_backend.CinePass.rows
    reserve = test_backend.CinePass.reserve
    evidence = test_backend.CinePass.evidence
    tearDown = test_backend.CinePass.tearDown

    def setUp(self):
        test_backend.CinePass.setUp(self)
        paid = self.reserve(self.a, "F8")
        self.api(self.a, "POST", f"/orders/{paid['id']}/pay", success=True)
        self.reserve(self.b, "F5")

    def snapshot(self):
        tables = ("cinemas auditoriums seats movies showtimes ticket_prices seat_snapshots "
                  "showtime_seats orders order_items payments tickets")
        hashes = {t: digest(self.rows(f"SELECT * FROM {t} ORDER BY rowid")) for t in tables.split()}
        return dict(halls=self.rows("SELECT cinema_id,id,name,active,external_id FROM auditoriums ORDER BY id"),
                    counts=self.rows("""SELECT (SELECT count(*) FROM showtimes),
                        (SELECT count(*) FROM seat_snapshots),(SELECT count(*) FROM ticket_prices)""")[0],
                    seats=self.rows("""SELECT k.label,ss.status,ss.order_id FROM showtime_seats ss
                        JOIN seats k ON k.id=ss.seat_id WHERE ss.showtime_id=6 AND k.label IN ('F5','F8')
                        ORDER BY k.label"""), sha12=digest(hashes))

    def refuse(self, method, path, **data):
        logs = self.rows("SELECT count(*) FROM import_logs")[0][0]
        audits = self.rows("SELECT count(*) FROM audit_logs")[0][0]
        before = self.snapshot()
        reply = self.staff.open("/api" + path, method=method, json=data)
        error = reply.json.get("error", {})
        after = self.snapshot()
        self.evidence(method=method, path=path, status=reply.status_code, error=error,
                      before=before, after=after)
        self.assertEqual((reply.status_code, error.get("code")), CONFLICT)
        self.assertIn("核對", error["message"])
        self.assertEqual(before, after)
        self.assertEqual(self.rows("SELECT count(*) FROM import_logs"), [(logs + int(path == IMPORT),)])
        self.assertEqual(self.rows("SELECT count(*) FROM audit_logs"), [(audits + int(path == IMPORT),)])
        if path == IMPORT:
            self.assertEqual(self.rows("SELECT status,detail FROM import_logs ORDER BY id DESC LIMIT 1"),
                             [("failed", CONFLICT[1])])

    def test_create(self):
        self.refuse("POST", HALLS, cinema_id=1, name=NAME, layout=[["F8"]])

    def test_rename_and_deactivate_atomic(self):
        self.api(self.staff, "POST", HALLS, 201, cinema_id=1, name="二廳", layout=[["A1"]])
        self.refuse("PATCH", HALLS + "/3", name="　" + NAME + " ", active=0)

    def test_disabled_name_still_reserved(self):
        self.api(self.staff, "DELETE", HALLS + "/1")
        self.refuse("POST", HALLS, cinema_id=1, name=NAME, layout=[["F8"]])

    def test_legacy_reactivation_and_manual_recovery(self):
        # A legacy inactive ID with different source and surrounding whitespace.
        self.sql.execute("""INSERT INTO auditoriums(cinema_id,name,layout,source,active)
                            VALUES(1,?,'[]','older',0)""", ("　" + NAME + " ",))
        old = self.snapshot()
        self.app = test_backend.create_app(self.config)
        self.assertEqual(self.snapshot(), old)
        self.staff = self.app.test_client()
        self.api(self.staff, "POST", "/auth/login", username="operator", password=self.secret)
        self.refuse("PATCH", HALLS + "/3", active=1)
        # Only after confirming these are different rooms, correct the name and enable.
        item = self.api(self.staff, "PATCH", HALLS + "/3", name="已確認二廳", active=1)["item"]
        self.assertEqual((item["id"], item["active"], item["name"]), (3, 1, "已確認二廳"))
        self.evidence(recovered=self.snapshot())

    def test_import_conflicting_new_id(self):
        data = json.loads(self.catalog.read_bytes())
        hall = data["auditoriums"][0]
        data["auditoriums"] += [dict(hall, id="sim-ok", name="新影廳"),
                                dict(hall, id="sim-duplicate", name="　" + NAME + " ")]
        data["showtimes"].append(dict(data["showtimes"][5], id="sim-extra", auditorium_id="sim-duplicate"))
        self.catalog.write_text(json.dumps(data))
        self.refuse("POST", IMPORT)

    def test_duplicate_within_batch(self):
        data = json.loads(self.catalog.read_bytes())
        for suffix in ("1", "2"):
            data["auditoriums"].append(dict(data["auditoriums"][0], id="sim-new-" + suffix, name="新影廳"))
        self.catalog.write_text(json.dumps(data))
        self.refuse("POST", IMPORT)

    def test_distinct_cinemas_same_name_and_idempotence(self):
        before = self.snapshot()
        self.assertEqual(before["halls"], [(1, 1, NAME, 1, "sim-15-1"), (2, 2, NAME, 1, "sim-22-1")])
        added = self.api(self.staff, "POST", IMPORT)["added"]
        self.assertFalse(any(added.values()))
        self.assertEqual(self.snapshot(), before)
        for cinema in (1, 2):
            item = self.api(self.staff, "POST", HALLS, 201, cinema_id=cinema, name="二廳",
                            layout=[["A1"]])["item"]
            self.assertEqual(self.api(self.staff, "PATCH", f"{HALLS}/{item['id']}",
                                      name="二廳")["item"]["id"], item["id"])
        self.evidence(before=before, added=added, after_cross_cinema=self.snapshot())

    def test_admin_rename_then_same_id_reimport(self):
        self.api(self.staff, "PATCH", HALLS + "/1", name="人工核定一廳")
        self.api(self.staff, "POST", HALLS, 201, cinema_id=1, name=NAME, layout=[["Z1"]])
        before = self.snapshot()
        added = self.api(self.staff, "POST", IMPORT)["added"]
        self.assertFalse(any(added.values()))
        self.assertEqual(before, self.snapshot())
        self.evidence(before=before, added=added, after=self.snapshot())

    def test_concurrent_create(self):
        second = self.app.test_client()
        self.api(second, "POST", "/auth/login", username="operator", password=self.secret)
        before = self.snapshot()
        gate = threading.Barrier(2)

        def create(client):
            gate.wait(timeout=5)
            response = client.post("/api" + HALLS, json=dict(cinema_id=1, name="三廳", layout=[["F8"]]))
            return response.status_code, response.json.get("error", {}).get("code")

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(create, (self.staff, second)))
        after = self.snapshot()
        self.evidence(before=before, after=after, results=results)
        self.assertCountEqual(results, [(201, None), CONFLICT])
        self.assertEqual(after["halls"], before["halls"] + [(1, 3, "三廳", 1, None)])
        self.assertEqual((after["seats"], after["counts"]), (before["seats"], before["counts"]))
        self.assertEqual(self.rows("SELECT count(*) FROM audit_logs WHERE action='admin.auditoriums.post'"),
                         [(1,)])

    def test_legacy_disable_and_reimport(self):
        self.sql.execute("""INSERT INTO auditoriums(cinema_id,name,layout,source)
                            VALUES(1,?,'[]','older')""", ("\t" + NAME, ))
        before = self.snapshot()
        self.api(self.staff, "PATCH", HALLS + "/3", active=0, name=NAME)
        after = self.snapshot()
        self.assertEqual(after["halls"][-1], (1, 3, NAME, 0, None))
        self.assertFalse(any(self.api(self.staff, "POST", IMPORT)["added"].values()))
        self.assertEqual(after, self.snapshot())
        self.evidence(before=before, disabled=after, reimported=self.snapshot())

    def test_concurrent_rename_import(self):
        second = self.app.test_client()
        self.api(second, "POST", "/auth/login", username="operator", password=self.secret)
        self.api(self.staff, "POST", HALLS, 201, cinema_id=1, name="二廳", layout=[["F8"]])
        data = json.loads(self.catalog.read_bytes())
        data["auditoriums"].append(dict(data["auditoriums"][0], id="sim-new", name="三廳"))
        self.catalog.write_text(json.dumps(data))
        before = self.snapshot()
        gate = threading.Barrier(2)

        def compete(client, method, path, body):
            gate.wait(timeout=5)
            response = client.open("/api" + path, method=method, json=body)
            return response.status_code, response.json.get("error", {}).get("code")

        with ThreadPoolExecutor(2) as pool:
            rename = pool.submit(compete, self.staff, "PATCH", HALLS + "/3", {"name": "三廳"})
            load = pool.submit(compete, second, "POST", IMPORT, {})
        results = [rename.result(), load.result()]
        after = self.snapshot()
        self.evidence(before=before, after=after, rename_import=results)
        self.assertCountEqual(results, [(200, None), CONFLICT])
        expected = ([(1, 3, "三廳", 1, None)] if rename.result()[0] == 200
                    else [(1, 3, "二廳", 1, None), (1, 4, "三廳", 1, "sim-new")])
        self.assertEqual(after["halls"], before["halls"][:2] + expected)
        self.assertEqual((after["seats"], after["counts"]), (before["seats"], before["counts"]))
