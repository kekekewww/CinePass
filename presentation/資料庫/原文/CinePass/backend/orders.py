"""Member orders and simulated ticketing. All transitions run under BEGIN IMMEDIATE."""

from base64 import b64encode
from datetime import datetime
from io import BytesIO
from secrets import token_urlsafe

import qrcode
from flask import Blueprint
from qrcode.image.svg import SvgPathFillImage

from .core import audit, body, fail, iso, require_unique_show, require_user, transaction

bp = Blueprint("orders", __name__)


def _release(db, now, order_id, status):
    # Close the order first. The schema only frees seats of a closed order.
    db.execute(
        "UPDATE orders SET status=?, updated_at=? WHERE id=? AND status='held'",
        (status, now, order_id),
    )
    db.execute(
        """UPDATE showtime_seats SET status='available', order_id=NULL
           WHERE order_id=? AND status='held'""", (order_id,)
    )


def expire(db, now):
    overdue = db.execute(
        "SELECT id FROM orders WHERE status='held' AND expires_at<=?", (now,)
    ).fetchall()
    for row in overdue:
        _release(db, now, row["id"], "expired")
        audit(db, now, None, "order.expired", f"order={row['id']}")
    return len(overdue)


def _valid_id(value):
    return type(value) is int and 0 < value < 2**63


def _owned_order(db, user_id, order_id):
    order = db.execute(
        "SELECT * FROM orders WHERE id=?", (order_id,)
    ).fetchone() if _valid_id(order_id) else None
    if not order:
        fail(404, "order_not_found", "查無此訂單")
    if order["user_id"] != user_id:
        fail(403, "forbidden", "僅限本人存取訂單")
    return order


def _details(db, order_id):
    order = dict(db.execute(
        """SELECT o.id, o.status, o.total, o.created_at, o.expires_at, o.updated_at,
                  o.showtime_id, m.title, s.starts_at, c.name cinema, a.name auditorium
           FROM orders o JOIN showtimes s ON s.id=o.showtime_id
           JOIN movies m ON m.id=s.movie_id
           JOIN auditoriums a ON a.id=s.auditorium_id
           JOIN cinemas c ON c.id=a.cinema_id WHERE o.id=?""", (order_id,)
    ).fetchone())
    for key in ("created_at", "expires_at", "updated_at"):
        order[key] = iso(order[key])
    order["items"] = []
    for row in db.execute(
        """SELECT i.seat_id, s.label, i.price_id, i.price_name, i.unit_price,
                  t.id, t.token, t.issued_at, t.redeemed_at
           FROM order_items i JOIN seats s ON s.id=i.seat_id
           LEFT JOIN tickets t ON t.item_id=i.id WHERE i.order_id=? ORDER BY i.id""",
        (order_id,),
    ):
        item = {k: row[k] for k in ("seat_id", "label", "price_id", "price_name", "unit_price")}
        item["ticket"] = None
        if row["id"] is not None:
            redeemed = row["redeemed_at"]
            item["ticket"] = {
                "id": row["id"], "token": row["token"], "issued_at": iso(row["issued_at"]),
                "redeemed_at": iso(redeemed) if redeemed is not None else None,
            }
        order["items"].append(item)
    return order


def _response(order, now):
    # Rendering QR codes should not block other members from buying seats.
    for item in order["items"]:
        ticket = item["ticket"]
        if ticket:
            image = qrcode.make(ticket["token"], image_factory=SvgPathFillImage)
            output = BytesIO()
            image.save(output)
            ticket["qr"] = "data:image/svg+xml;base64," + b64encode(output.getvalue()).decode("ascii")
    return {"order": order, "server_time": iso(now)}


@bp.get("/api/orders")
def history():
    with transaction() as (db, now):
        user = require_user(db)
        expire(db, now)
        ids = db.execute(
            "SELECT id FROM orders WHERE user_id=? ORDER BY id DESC", (user["id"],)
        )
        return {"orders": [_details(db, row["id"]) for row in ids], "server_time": iso(now)}


@bp.get("/api/orders/<int:order_id>")
def detail(order_id):
    with transaction() as (db, now):
        user = require_user(db)
        _owned_order(db, user["id"], order_id)
        expire(db, now)
        order = _details(db, order_id)
    return _response(order, now)


def _quote(db, now, show_id, items):
    if not _valid_id(show_id) or not isinstance(items, list) or not items:
        fail(400, "invalid_order", "請指定場次及至少一個座位")
    show = db.execute(
        """SELECT s.starts_at FROM showtimes s JOIN movies m ON m.id=s.movie_id
           JOIN auditoriums a ON a.id=s.auditorium_id JOIN cinemas c ON c.id=a.cinema_id
           WHERE s.id=? AND s.active=1 AND m.active=1 AND a.active=1 AND c.active=1""",
        (show_id,),
    ).fetchone()
    if not show or datetime.fromisoformat(show["starts_at"]).timestamp() <= now:
        fail(409, "showtime_closed", "此場次已停止售票")
    require_unique_show(db, now, show_id)
    prices = {r["id"]: r for r in db.execute(
        "SELECT id, name, amount FROM ticket_prices WHERE showtime_id=? AND active=1", (show_id,)
    )}
    selected = {}
    for item in items:
        if not isinstance(item, dict) or not all(_valid_id(item.get(k)) for k in ("seat_id", "price_id")):
            fail(400, "invalid_item", "請指定座位及票種")
        seat_id = item["seat_id"]
        if seat_id in selected:
            fail(400, "duplicate_seat", "座位不可重複")
        price = prices.get(item["price_id"])
        if price is None:
            fail(409, "price_unavailable", "此場次無法使用指定票種")
        selected[seat_id] = price
    return selected


@bp.post("/api/orders")
def reserve():
    with transaction() as (db, now):
        user = require_user(db)
        data = body()
        show_id = data.get("showtime_id")
        selected = _quote(db, now, show_id, data.get("items"))
        expire(db, now)
        total = sum(price["amount"] for price in selected.values())
        order_id = db.execute(
            """INSERT INTO orders(user_id, showtime_id, status, total, created_at, expires_at, updated_at)
               VALUES(?, ?, 'held', ?, ?, ?, ?)""",
            (user["id"], show_id, total, now, now + 300, now),
        ).lastrowid
        for seat_id, price in selected.items():
            held = db.execute(
                """UPDATE showtime_seats SET status='held', order_id=?
                   WHERE showtime_id=? AND seat_id=? AND status='available' AND order_id IS NULL""",
                (order_id, show_id, seat_id),
            )
            if held.rowcount != 1:
                fail(409, "seat_unavailable", "所選座位無法全部保留，請重新選位")
            db.execute(
                """INSERT INTO order_items(order_id, seat_id, price_id, unit_price, price_name)
                   VALUES(?, ?, ?, ?, ?)""",
                (order_id, seat_id, price["id"], price["amount"], price["name"]),
            )
        audit(db, now, user["id"], "order.held", f"order={order_id}")
        return _response(_details(db, order_id), now), 201


def _pay(db, now, order, success):
    order_id = order["id"]
    if success:
        require_unique_show(db, now, order["showtime_id"])
    db.execute(
        "INSERT INTO payments(order_id, amount, status, created_at) VALUES(?, ?, ?, ?)",
        (order_id, order["total"], "success" if success else "failed", now),
    )
    if success:
        # The schema checks payment, total and held seats here, then sells and issues.
        # A seat left unsold is caught by the row count below and rolls back.
        db.execute("UPDATE orders SET status='paid', updated_at=? WHERE id=?", (now, order_id))
        items = db.execute(
            "SELECT id, seat_id FROM order_items WHERE order_id=?", (order_id,)
        ).fetchall()
        for item in items:
            sold = db.execute(
                """UPDATE showtime_seats SET status='sold'
                   WHERE showtime_id=? AND seat_id=? AND order_id=? AND status='held'""",
                (order["showtime_id"], item["seat_id"], order_id),
            )
            if sold.rowcount != 1:
                fail(409, "seat_unavailable", "座位保留已失效")
            db.execute(
                "INSERT INTO tickets(item_id, token, issued_at) VALUES(?, ?, ?)",
                (item["id"], token_urlsafe(24), now),
            )
    else:
        _release(db, now, order_id, "failed")


def _transition(order_id, *, cancel):
    with transaction() as (db, now):
        user = require_user(db)
        expire(db, now)
        order = _owned_order(db, user["id"], order_id)
        if cancel:
            target = "cancelled"
        else:
            success = body().get("success")
            if type(success) is not bool:
                fail(400, "invalid_payment", "模擬付款結果須為布林值")
            target = "paid" if success else "failed"

        if order["status"] == "held":
            if cancel:
                _release(db, now, order_id, target)
            else:
                _pay(db, now, order, success)
            audit(db, now, user["id"], f"order.{target}", f"order={order_id}")
        elif order["status"] not in (target, "expired"):
            fail(409, "order_conflict", "訂單狀態已變更，無法執行此操作")
        result = _details(db, order_id)
    # A late request must commit the expiry and release before reporting 409.
    if result["status"] == "expired":
        fail(409, "order_expired", "訂單已逾期，請重新選位")
    return _response(result, now)


@bp.post("/api/orders/<int:order_id>/pay")
def pay(order_id):
    return _transition(order_id, cancel=False)


@bp.post("/api/orders/<int:order_id>/cancel")
def cancel_order(order_id):
    return _transition(order_id, cancel=True)


@bp.post("/api/tickets/redeem")
def redeem():
    with transaction() as (db, now):
        admin = require_user(db, admin=True)
        token = body().get("token")
        if not isinstance(token, str) or not token or not token.isascii():
            fail(400, "invalid_token", "請提供電子票代碼")
        ticket = db.execute(
            """SELECT t.id FROM tickets t JOIN order_items i ON i.id=t.item_id
               JOIN orders o ON o.id=i.order_id WHERE t.token=? AND o.status='paid'""",
            (token,),
        ).fetchone()
        if not ticket:
            fail(404, "ticket_not_found", "查無有效票券")
        redeemed = db.execute(
            "UPDATE tickets SET redeemed_at=?, redeemed_by=? WHERE id=? AND redeemed_at IS NULL",
            (now, admin["id"], ticket["id"]),
        )
        if redeemed.rowcount != 1:
            fail(409, "already_redeemed", "此票已核銷")
        audit(db, now, admin["id"], "ticket.redeemed", f"ticket={ticket['id']}")
        return {"ticket": {"id": ticket["id"], "redeemed_at": iso(now)}}
