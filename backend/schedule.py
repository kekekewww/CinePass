import json
from datetime import date

from flask import Blueprint, request

from .core import (current_user, fail, iso, require_unique_show, sale_blocks,
                   slot_key, transaction)
from .orders import expire
from .posters import POSTERS, poster_file

bp = Blueprint("schedule", __name__, url_prefix="/api")

_ACTIVE = """
    FROM showtimes s JOIN movies m ON m.id=s.movie_id
    JOIN cinemas c ON c.id=s.cinema_id JOIN auditoriums a ON a.id=s.auditorium_id
    WHERE s.active AND m.active AND c.active AND a.active
"""


@bp.get("/cinemas")
def cinemas():
    with transaction() as (db, _):
        rows = db.execute("SELECT id,name,source FROM cinemas WHERE active ORDER BY id")
        return {"cinemas": list(map(dict, rows))}


@bp.get("/movies")
def movies():
    with transaction() as (db, _):
        rows = db.execute(
            """SELECT id,title,duration_minutes,rating,synopsis,source,poster
               FROM movies WHERE active AND instr(lower(title),lower(?)) ORDER BY id""",
            (request.args.get("q", "").strip(),))
        movies = list(map(dict, rows))
    public = {name: "/data/" + name for name in POSTERS if poster_file(name)}
    for movie in movies:
        movie["poster"] = public.get(movie["poster"])
    return {"movies": movies}


@bp.get("/showtimes")
def showtimes():
    query = """
        SELECT s.id,s.movie_id,m.title,s.cinema_id,c.name cinema,s.auditorium_id,a.name auditorium,
               s.starts_at,s.version,s.source,s.surcharge,s.seat_status,s.price_status,
               (SELECT count(*) FROM showtime_seats ss
                WHERE ss.showtime_id=s.id AND ss.status='available') available
    """ + _ACTIVE
    args = []
    for field in ("movie_id", "cinema_id"):
        if field in request.args:
            value = request.args.get(field, type=int)
            if not value or not 0 < value < 2**63:
                fail(400, "invalid_id", "查詢編號須為正整數")
            args.append(value)
            query += f" AND s.{field}=?"
    if "date" in request.args:
        try:
            day = date.fromisoformat(request.args["date"])
        except ValueError:
            fail(400, "invalid_date", "日期格式應為 YYYY-MM-DD")
        query += " AND substr(s.starts_at,1,10)=?"
        args.append(day.isoformat())
    with transaction() as (db, now):
        expire(db, now)
        blocked = sale_blocks(db, now)
        shows = []
        for row in db.execute(query + " ORDER BY s.starts_at,s.id", args):
            show = dict(row)
            prices = db.execute(
                "SELECT id,name,amount FROM ticket_prices WHERE showtime_id=? AND active ORDER BY id",
                (row["id"],))
            show["prices"] = list(map(dict, prices))
            key = slot_key(show["auditorium_id"], show["starts_at"])
            show["bookable"] = bool(show["id"] not in blocked and show["prices"] and
                                    show["available"] and key[1].timestamp() > now)
            shows.append(show)
        return {"server_time": iso(now), "showtimes": shows}


@bp.get("/showtimes/<int:show_id>/seats")
def seats(show_id):
    with transaction() as (db, now):
        if show_id >= 2**63 or not db.execute("SELECT 1 " + _ACTIVE + " AND s.id=?", (show_id,)).fetchone():
            fail(404, "not_found", "查無場次")
        require_unique_show(db, now, show_id)
        snapshot = db.execute("SELECT layout,captured_at FROM seat_snapshots WHERE showtime_id=?",
                              (show_id,)).fetchone()
        if not snapshot:
            fail(409, "no_snapshot", "此場尚無座位圖")
        expire(db, now)
        user = current_user(db)
        rows = db.execute(
            """SELECT s.id,s.label,ss.status,o.user_id FROM showtime_seats ss
               JOIN seats s ON s.id=ss.seat_id LEFT JOIN orders o ON o.id=ss.order_id
               WHERE ss.showtime_id=? ORDER BY s.id""", (show_id,))
        return dict(server_time=iso(now), showtime_id=show_id, captured_at=snapshot["captured_at"],
                    layout=json.loads(snapshot["layout"]),
                    seats=[dict(id=r["id"], label=r["label"], status=r["status"],
                                mine=bool(user and user["id"] == r["user_id"])) for r in rows])
