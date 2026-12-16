"""Admin views. Only names from static projections reach SQL identifiers."""
import json
import sqlite3
from datetime import datetime

from flask import Blueprint, request

from .catalog import create_snapshot, require_distinct_auditorium, validate_layout
from .core import (TAIPEI, audit, body, effective_duration, fail, iso, pending_conflicts, reject_trigger,
                   require_free_hall, require_user, transaction)
from .orders import expire
from .posters import poster_file

bp = Blueprint("admin", __name__, url_prefix="/api/admin")


_SAFE = {
    "users": "id,username,role,active,created_at",
    "cinemas": "id,name,source,external_id,active",
    "auditoriums": "id,cinema_id,name,layout,source,external_id,active",
    "movies": "id,title,duration_minutes,rating,synopsis,poster,source,external_id,active",
    "showtimes": ("id,cinema_id,auditorium_id,movie_id,starts_at,version,surcharge,"
                  "seat_status,price_status,source,external_id,active"),
    "ticket_prices": "id,showtime_id,name,amount,active",
    "seats": "id,auditorium_id,label",
    "seat_snapshots": "id,showtime_id,captured_at,layout,unavailable",
    "showtime_seats": "showtime_id,seat_id,status,order_id",
    "orders": "id,user_id,showtime_id,status,total,created_at,expires_at,updated_at",
    "order_items": "id,order_id,seat_id,price_id,unit_price,price_name",
    "payments": "id,order_id,amount,status,created_at",
    "tickets": "id,item_id,issued_at,redeemed_at,redeemed_by",
    "import_logs": "id,user_id,created_at,status",
    "audit_logs": "id,user_id,created_at,action,detail",
}


def _layout(value):
    validate_layout(value)
    return json.dumps(value, ensure_ascii=False)


def _number(name, default, minimum, maximum):
    value = request.args.get(name, str(default))
    if (not value.isascii() or not value.isdecimal() or len(value) > 10
            or not minimum <= int(value) <= maximum):
        fail(400, "invalid_field", f"{name} 必須是 {minimum} 到 {maximum} 的整數")
    return int(value)


# References anchoring the first seat snapshot are immutable after creation.
_REQUIRED = {
    "cinemas": ("name",),
    "movies": ("title",),
    "auditoriums": ("cinema_id", "name", "layout"),
    "showtimes": ("cinema_id", "auditorium_id", "movie_id", "starts_at", "version"),
    "ticket_prices": ("showtime_id", "name", "amount"),
}
_PATCH = {
    "cinemas": {"name", "active"},
    "movies": {"title", "duration_minutes", "rating", "synopsis", "poster", "active"},
    "auditoriums": {"name", "active"},
    "showtimes": {"movie_id", "starts_at", "version", "surcharge", "active"},
    "ticket_prices": {"name", "amount", "active"},
    "users": {"active"},
}


def _values(table, creating):
    data = body()
    required = set(_REQUIRED[table]) if creating else set()
    if not data or required - data.keys() or data.keys() - (_PATCH[table] | required):
        fail(400, "invalid_field", "缺少必要欄位或含不允許的欄位")
    for key, value in data.items():
        if key == "active":
            if type(value) not in (int, bool) or value not in (0, 1):
                fail(400, "invalid_field", "active 必須是 0 或 1")
            data[key] = int(value)
        elif key.endswith("_id") or key in ("duration_minutes", "amount", "surcharge"):
            minimum = 0 if key in ("amount", "surcharge") else 1
            maximum = 2**63 - 1 if key.endswith("_id") else 1000000
            if type(value) is not int or not minimum <= value <= maximum:
                fail(400, "invalid_field", f"{key} 必須是 {minimum} 到 {maximum} 的整數")
        elif key == "poster":
            if value is None or (isinstance(value, str) and not value.strip()):
                data[key] = None
            elif not isinstance(value, str) or poster_file(value) is None:
                fail(400, "invalid_field", "海報僅限可用的本地素材")
        elif key == "layout":
            data[key] = _layout(value)
        elif key == "starts_at":
            try:
                dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    raise ValueError
                data[key] = dt.astimezone(TAIPEI).isoformat()
            except (AttributeError, ValueError, OverflowError, OSError):
                fail(400, "invalid_time", "請提供含時區的 ISO 開演時間")
        else:
            limit = 5000 if key == "synopsis" else 250
            if not isinstance(value, str) or len(value) > limit or "\x00" in value:
                fail(400, "invalid_field", f"{key} 必須是 {limit} 字內的文字")
            data[key] = value.strip()
            if not data[key] and key in ("title", "name", "version"):
                fail(400, "invalid_field", f"{key} 不可空白")
    return data


def _read(db, table, row_id):
    if row_id > 2**63 - 1:
        fail(404, "not_found", "查無此紀錄")
    row = db.execute(f"SELECT {_SAFE[table]} FROM {table} WHERE id=?", (row_id,)).fetchone()
    if row is None:
        fail(404, "not_found", "查無此紀錄")
    return _item(row)


def _item(row):
    result = dict(row)
    for key in ("layout", "unavailable"):
        if result.get(key):
            result[key] = json.loads(result[key])
    for key in ("created_at", "updated_at", "expires_at", "issued_at", "redeemed_at"):
        if result.get(key) is not None:
            result[key] = iso(result[key])
    return result


def _list(db, table):
    limit = _number("limit", 50, 1, 200)
    offset = _number("offset", 0, 0, 2147483647)
    order = "showtime_id DESC,seat_id" if table == "showtime_seats" else "id DESC"
    total = db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
    rows = db.execute(f"SELECT {_SAFE[table]} FROM {table} ORDER BY {order} LIMIT ? OFFSET ?",
                      (limit, offset))
    return dict(table=table, items=[_item(row) for row in rows],
                total=total, limit=limit, offset=offset)


@bp.get("/records/<table>")
def records(table):
    with transaction() as (db, now):
        require_user(db, admin=True)
        if table not in _SAFE:
            fail(404, "not_found", "查無可供查詢的資料表")
        expire(db, now)
        return _list(db, table)


@bp.route("/<table>", methods=["GET", "POST"])
@bp.route("/<table>/<int:row_id>", methods=["GET", "PATCH", "DELETE"])
def manage(table, row_id=None):
    with transaction() as (db, now):
        user = require_user(db, admin=True)
        if table not in _PATCH:
            fail(404, "not_found", "查無可管理的資料表")
        expire(db, now)
        current = _read(db, table, row_id) if row_id is not None else None
        if request.method in ("GET", "HEAD"):
            return {"item": current} if current else _list(db, table)
        if table == "users" and (request.method != "PATCH" or current["role"] != "member"):
            fail(403, "forbidden", "只允許變更一般會員啟用狀態")
        values = {"active": 0} if request.method == "DELETE" else _values(table, current is None)
        try:
            if current:
                _check_update(db, table, current, values)
                assignments = ",".join(f"{key}=?" for key in values)
                db.execute(f"UPDATE {table} SET {assignments} WHERE id=?", (*values.values(), row_id))
            else:
                row_id = _create(db, table, values, now)
        except sqlite3.IntegrityError as exc:
            reject_trigger(exc)
            fail(409, "conflict", "資料重複或違反關聯限制")
        require_free_hall(db, now, _rescheduled(db, table, row_id, current, values))
        if table == "users" and not values["active"]:
            db.execute("DELETE FROM sessions WHERE user_id=?", (row_id,))
        audit(db, now, user["id"], f"admin.{table}.{request.method.lower()}",
              f"id={row_id},fields={','.join(sorted(values))}")
        return {"item": _read(db, table, row_id)}, 200 if current else 201


def _rescheduled(db, table, row_id, current, values):
    """Shows whose hours this request claimed or extended. Other edits stay allowed,
    so an overlap from an older database never blocks disabling or repricing it."""
    if table == "showtimes":
        before = current or {}
        if values.get("active", before.get("active", 1)) and any(
               key in values and values[key] != before.get(key)
               for key in ("starts_at", "movie_id", "active")):
            return {row_id}
    elif (table == "movies" and current and "duration_minutes" in values
          and effective_duration(values["duration_minutes"]) > effective_duration(current["duration_minutes"])):
        return {row[0] for row in db.execute("SELECT id FROM showtimes WHERE movie_id=?", (row_id,))}
    return set()


def _check_update(db, table, current, values):
    if table == "auditoriums":
        name = values.get("name", current["name"])
        # Keep deactivation available even for legacy duplicates.
        if name.strip() != current["name"].strip() or (not current["active"] and values.get("active")):
            require_distinct_auditorium(db, current["cinema_id"], name, current["id"])
    if table == "showtimes" and any(
        key in values and values[key] != current[key]
        for key in ("starts_at", "version", "movie_id")
    ):
        if db.execute("SELECT 1 FROM orders WHERE showtime_id=? LIMIT 1",
                      (current["id"],)).fetchone():
            fail(409, "conflict", "已有訂單紀錄，請另建場次")


def _create(db, table, values, now):
    if table == "auditoriums":
        require_distinct_auditorium(db, values["cinema_id"], values["name"])
    if table == "showtimes":
        hall = _read(db, "auditoriums", values["auditorium_id"])
        if hall["cinema_id"] != values["cinema_id"]:
            fail(400, "invalid_field", "影廳不屬於指定影城")
    columns = ",".join(values)
    placeholders = ",".join("?" for _ in values)
    row_id = db.execute(f"INSERT INTO {table} ({columns}) VALUES ({placeholders})",
                        tuple(values.values())).lastrowid
    if table == "showtimes":
        create_snapshot(db, row_id, hall["id"], iso(now), hall["layout"], [])
    return row_id


@bp.get("/stats")
def stats():
    with transaction() as (db, now):
        require_user(db, admin=True)
        expire(db, now)
        orders = dict(db.execute("SELECT status,count(*) FROM orders GROUP BY status"))
        seats = dict(db.execute("SELECT status,count(*) FROM showtime_seats GROUP BY status"))
        tickets, redeemed = db.execute("SELECT count(*),count(redeemed_at) FROM tickets").fetchone()
        members = db.execute("SELECT count(*) FROM users WHERE role='member'").fetchone()[0]
        revenue = db.execute("SELECT coalesce(sum(total),0) FROM orders WHERE status='paid'").fetchone()[0]
        return dict(pending_conflicts=list(pending_conflicts(db, now)),
                    orders_by_status=orders, revenue=revenue, paid_orders=orders.get("paid", 0),
                    tickets=tickets, redeemed=redeemed, members=members,
                    held_seats=seats.get("held", 0), sold_seats=seats.get("sold", 0),
                    available_seats=seats.get("available", 0))
