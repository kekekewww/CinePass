"""One connection per transaction. The clock is sampled only after the write lock."""
import hashlib
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from flask import current_app, g, request

TAIPEI = timezone(timedelta(hours=8))
COOKIE = "cinepass_session"
MISSING_DURATION_MINUTES = 240
_DURATION_HINT = f"片長未填，暫以 {MISSING_DURATION_MINUTES} 分鐘計算，請補片長"


def effective_duration(minutes):
    return MISSING_DURATION_MINUTES if minutes is None else minutes


class Problem(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code


def fail(status, code, message):
    raise Problem(status, code, message)


def iso(seconds):
    return datetime.fromtimestamp(seconds, TAIPEI).isoformat()


def slot_key(hall, starts_at):
    # Compare instants, including older rows with a different offset or precision.
    return hall, datetime.fromisoformat(starts_at.replace("Z", "+00:00"))


def _occupying(db, now):
    """Read under BEGIN IMMEDIATE. Disabling a show cannot release a live claim."""
    return db.execute(
        """WITH claims AS (
               SELECT showtime_id, sum(status='paid') paid FROM orders
               WHERE status='paid' OR (status='held' AND expires_at>?) GROUP BY showtime_id
           )
           SELECT s.id,s.auditorium_id,s.starts_at,m.duration_minutes,c.paid,
                  a.cinema_id,a.name hall_name,a.active hall_active
           FROM showtimes s JOIN movies m ON m.id=s.movie_id
           JOIN auditoriums a ON a.id=s.auditorium_id
           LEFT JOIN claims c ON c.showtime_id=s.id
           WHERE s.active=1 OR c.showtime_id IS NOT NULL""", (now,)).fetchall()


def occupied_starts(db, now):
    """For catalog identity checks only. Matching an ID never authorizes a sale."""
    owners = {}
    for row in _occupying(db, now):
        key = slot_key(row["auditorium_id"], row["starts_at"])
        owners.setdefault(key, set()).add(row["id"])
    return owners


def slot_conflict():
    fail(409, "showtime_conflict",
         f"同一影廳在此開演時間已有其他啟用場次、已售票或有效保留，請洽管理員調整場次。若{_DURATION_HINT}")


@dataclass(frozen=True)
class _Slot:
    id: int
    hall: int
    start: datetime
    end: datetime
    estimated: bool
    # None = no live orders, zero = held only, positive = paid orders.
    paid: int | None


def _intervals(db, now, *, selling=False):
    """Only sales group legacy IDs by exact trimmed name within one cinema.
    Scheduling and catalog identity continue to use the original auditorium IDs.
    """
    halls = {}
    for row in _occupying(db, now):
        hall, start = slot_key(row["auditorium_id"], row["starts_at"])
        minutes = row["duration_minutes"]
        estimated = not isinstance(minutes, int) or minutes <= 0
        try:
            end = start + timedelta(minutes=MISSING_DURATION_MINUTES if estimated else minutes)
        except OverflowError:
            fail(400, "invalid_time", "片長與開演時間超出可表示範圍")
        slot = _Slot(row["id"], hall, start, end, estimated, row["paid"])
        key = hall
        if selling:
            if not row["hall_active"] and slot.paid is None:
                continue
            key = (row["cinema_id"], row["hall_name"].strip())
        halls.setdefault(key, []).append(slot)
    return halls


def _overlaps(slots, *, selling):
    """Half-open intervals. A later start at the exact finish is safe for known films."""
    slots.sort(key=lambda s: (s.start, s.id))
    for i, first in enumerate(slots):
        # A provisional end must not release an unknown film's outstanding claims.
        unresolved = selling and first.estimated and first.paid is not None
        for j in range(i + 1, len(slots)):
            second = slots[j]
            if not unresolved and second.start >= first.end:
                break
            yield first, second


def require_free_hall(db, now, show_ids):
    """Check new or extended claims after reconciling the entire write batch."""
    if not show_ids:
        return
    for slots in _intervals(db, now).values():
        for first, second in _overlaps(slots, selling=False):
            if first.id not in show_ids and second.id not in show_ids:
                continue
            other = second if first.id in show_ids else first
            hint = _DURATION_HINT if first.estimated or second.estimated else "請調整時間或影廳"
            fail(409, "showtime_conflict",
                 f"同一影廳時段重疊：場次 {other.id} 占用 "
                 f"{other.start.astimezone(TAIPEI):%Y-%m-%d %H:%M} 至 "
                 f"{other.end.astimezone(TAIPEI):%Y-%m-%d %H:%M}，{hint}")


def pending_conflicts(db, now):
    """Live, read-only admin findings. No ticket credentials or customer data."""
    for slots in _intervals(db, now, selling=True).values():
        for slot in slots:
            if slot.estimated:
                yield dict(status="待處理", auditorium_id=slot.hall, showtime_ids=[slot.id],
                           reason="duration_missing", paid_orders=[slot.paid or 0])
        for pair in _overlaps(slots, selling=True):
            ordered = sorted(pair, key=lambda s: s.id)
            issue = dict(status="待處理", auditorium_id=ordered[0].hall,
                         showtime_ids=[s.id for s in ordered], reason="showtime_conflict",
                         paid_orders=[s.paid or 0 for s in ordered])
            if ordered[0].hall != ordered[1].hall:
                issue["auditorium_ids"] = [s.hall for s in ordered]
            yield issue


def sale_blocks(db, now):
    """Recompute inside the request's write lock, even when the UI filtered out a peer."""
    return {sid: issue["reason"] for issue in pending_conflicts(db, now)
            for sid in issue["showtime_ids"]}


def reject_trigger(exc):
    """A guard in schema.sql fired: a defect or a damaged file, not a user conflict."""
    if getattr(exc, "sqlite_errorname", "") == "SQLITE_CONSTRAINT_TRIGGER":
        current_app.logger.error("SQLite guard %s", exc)
        fail(500, "integrity_violation", "資料一致性檢查未通過，本次操作未寫入，請洽管理員")


def require_unique_show(db, now, show_id):
    reason = sale_blocks(db, now).get(show_id)
    if reason == "duration_missing":
        fail(409, reason, "此場片長待確認，暫停售票，請改選其他場次或查詢原訂單")
    if reason:
        fail(409, reason, "影廳放映時段有衝突，暫停售票，請改選其他場次或查詢原訂單")


def connection():
    db = sqlite3.connect(current_app.config["DATABASE"], timeout=10, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


@contextmanager
def transaction():
    db = connection()
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            now = current_app.config["CLOCK"]()
            g.now = now
            yield db, now
    finally:
        db.close()


def body():
    try:
        data = request.get_json()
    except RecursionError:
        fail(400, "invalid_json", "JSON 巢狀過深")
    if not isinstance(data, dict):
        fail(400, "invalid_json", "請傳入 JSON 物件")
    return data


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def session_digest():
    return digest(request.cookies.get(COOKIE, ""))


def current_user(db):
    return db.execute(
        """SELECT u.id,u.username,u.role FROM sessions s JOIN users u ON u.id=s.user_id
           WHERE s.digest=? AND s.expires_at>? AND u.active=1""",
        (session_digest(), g.now),
    ).fetchone()


def require_user(db, admin=False):
    user = current_user(db)
    if not user:
        fail(401, "unauthorized", "請先登入")
    if admin and user["role"] != "admin":
        fail(403, "forbidden", "限管理員操作")
    return user


def audit(db, now, user_id, action, detail):
    db.execute("INSERT INTO audit_logs(user_id,created_at,action,detail) VALUES(?,?,?,?)",
               (user_id, now, action, detail))
