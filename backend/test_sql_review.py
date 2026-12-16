"""Read-only manual G5 report on isolated showtimes. No live DB or server."""
import sqlite3
import unittest
from contextlib import closing

from . import core, test_backend, test_c12_duplicate_rules as legacy


class Review(unittest.TestCase):
    setUp = legacy.DuplicateSales.setUp
    tearDown = legacy.DuplicateSales.tearDown
    api = legacy.DuplicateSales.api
    rows = legacy.DuplicateSales.rows
    evidence = legacy.DuplicateSales.evidence
    create = legacy.DuplicateSales.create
    add_show = legacy.DuplicateSales.add_show
    reserve = legacy.DuplicateSales.reserve
    legacy_name = legacy.DuplicateSales.legacy

    def report(self, stage, compare=True, clock=None):
        with closing(sqlite3.connect(self.dbfile.as_uri()+"?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            old = test_backend.audit_database(lambda q: db.execute(q).fetchall())
            query = test_backend.REVIEW_SQL
            if clock is not None:
                # Keep the real immutable expiry. Bind only the report's observation time.
                query = query.replace("unixepoch('now','subsec')", ":now")
            rows = db.execute(query, {"now": clock}).fetchall()
            self.assertEqual(db.total_changes, 0)
            if compare:
                db.row_factory = sqlite3.Row
                now = clock if clock is not None else db.execute("SELECT unixepoch('now','subsec')").fetchone()[0]
                expected = [(r["reason"], sorted(r["showtime_ids"]), sum(r["paid_orders"]))
                            for r in core.pending_conflicts(db, now)]
                actual = [(r[0], [r[1]], r[6]) if r[2] is None else
                          ("showtime_conflict", sorted(r[1:3]), r[6]+r[8]) for r in rows]
                self.assertEqual(old, [])
                self.assertCountEqual(actual, expected)
        self.evidence(stage=stage, sqlite=sqlite3.sqlite_version, old=old, review=rows,
                      compared=compare, readonly=True, clock=clock)
        return rows

    def test_pair_and_other_cinema(self):
        other, = self.rows("SELECT id FROM auditoriums WHERE cinema_id<>? AND name='模擬一廳'",
                           self.show["cinema_id"])
        self.add_show(other[0], "19:30")
        self.assertEqual(self.report("other cinema and internal space"), [])
        self.legacy_name("\u3000模擬一廳\t\xa0")
        self.sql.execute("UPDATE showtimes SET starts_at='2026-12-24T11:30:00Z' WHERE id=?", (self.late,))
        pair = ("same_name_overlap", self.late, self.early, self.show["cinema_id"],
                self.alias, self.hall, 0, 0, 0, 0)
        self.assertEqual(self.report("equal start"), [pair])
        self.sql.execute("UPDATE showtimes SET starts_at='2026-12-24T13:21:59.999999Z' WHERE id=?", (self.late,))
        self.assertEqual(self.report("one microsecond")[0][1:3], (self.early, self.late))
        self.sql.execute("UPDATE showtimes SET starts_at='2026-12-24T13:22:00.0Z' WHERE id=?", (self.late,))
        self.assertEqual(self.report("touch"), [])

    def test_paid_across_and_within_ids(self):
        oid = self.reserve(self.early)["order"]["id"]
        self.api(self.b, "POST", f"/orders/{oid}/pay", success=True)
        later = self.add_show(self.hall, "23:31")
        self.sql.execute("UPDATE auditoriums SET active=0 WHERE id=?", (self.hall,))
        self.sql.execute("UPDATE showtimes SET active=0 WHERE id=?", (self.early,))
        self.sql.execute("UPDATE movies SET duration_minutes=NULL WHERE id=?", (self.movie,))
        self.legacy_name()
        self.assertEqual([r[0] for r in self.report("inactive hall with paid claim")],
                         ["duration_missing", "same_name_overlap"])
        self.sql.execute("UPDATE auditoriums SET active=1 WHERE id=?", (self.hall,))
        rows = self.report("paid over 240 min")
        self.assertEqual(rows[-1][:3], ("unresolved_duration", self.early, later))
        self.assertEqual(rows[-1][6:8], (1, 0))

    def test_hold_expiry(self):
        oid = self.reserve(self.early)["order"]["id"]
        [(expiry,)] = self.rows("SELECT expires_at FROM orders WHERE id=?", oid)
        self.sql.execute("UPDATE movies SET duration_minutes=NULL WHERE id=?", (self.movie,))
        self.sql.execute("UPDATE showtimes SET starts_at='2026-12-24T23:30:00+08:00' WHERE id=?", (self.late,))
        self.legacy_name()
        rows = self.report("held at 240 min", clock=expiry-0.001)
        self.assertEqual(rows[-1][:3], ("unresolved_duration", self.early, self.late))
        self.assertEqual(rows[-1][6:8], (0, 1))
        self.assertEqual([r[0] for r in self.report("expired", clock=expiry)], ["duration_missing"])
        self.sql.execute("UPDATE showtimes SET active=0 WHERE id=?", (self.early,))
        self.assertEqual(self.report("inactive without live claim", clock=expiry), [])

    def test_time_limit(self):
        for stamp in ("2026-12-24T19:30:00", "2026-12-24T19:30:00.1234567Z", "bad"):
            self.sql.execute("UPDATE showtimes SET starts_at=? WHERE id=?", (stamp, self.early))
            self.assertEqual([r[:2] for r in self.report(stamp, compare=False)],
                             [("time_unverified", self.early)])
