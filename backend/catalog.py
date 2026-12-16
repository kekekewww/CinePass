"""CinePass V4.1 offline import. Transaction and import log belong to the caller."""

import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone

from .core import (fail, occupied_starts, reject_trigger, require_free_hall, slot_conflict,
                   slot_key)


TAIPEI = timezone(timedelta(hours=8))


def _require(valid, field):
    if not valid:
        fail(400, "invalid_catalog", f"目錄欄位缺漏、格式錯誤或資料衝突：{field}")


def _text(value, field):
    _require(isinstance(value, str) and value.strip() and "\x00" not in value, field)
    return value


def _timestamp(value, field):
    try:
        parsed = datetime.fromisoformat(_text(value, field).replace("Z", "+00:00"))
        _require(parsed.tzinfo is not None, field)
        return parsed.astimezone(TAIPEI).isoformat()
    except (ValueError, OverflowError):
        fail(400, "invalid_catalog", f"{field} 需要含時區的日期時間")


def validate_layout(layout):
    """Validate aisle gaps and return seat labels in display order."""
    _require(isinstance(layout, list) and layout, "layout")
    labels = []
    for row in layout:
        _require(isinstance(row, list) and row, "layout")
        labels.extend(_text(label, "layout") for label in row if label is not None)
    _require(labels and len(labels) == len(set(labels)), "layout")
    return labels


def _blocked(unavailable, labels):
    _require(isinstance(unavailable, list) and all(isinstance(x, str) for x in unavailable),
             "unavailable")
    blocked = set(unavailable)
    _require(len(blocked) == len(unavailable) and blocked.issubset(labels), "unavailable")
    return blocked


def create_snapshot(db, showtime_id, auditorium_id, captured_at, layout, unavailable):
    """Store the first successful seat map. Never infer sales from blocked seats."""
    labels = validate_layout(layout)
    blocked = _blocked(unavailable, labels)
    stamp = _timestamp(captured_at, "captured_at")
    db.execute(
        "INSERT INTO seat_snapshots(showtime_id,captured_at,layout,unavailable) VALUES (?,?,?,?)",
        (showtime_id, stamp, json.dumps(layout), json.dumps(unavailable)),
    )
    db.executemany(
        "INSERT INTO seats(auditorium_id,label) VALUES (?,?) ON CONFLICT(auditorium_id,label) DO NOTHING",
        ((auditorium_id, label) for label in labels),
    )
    ids = dict(db.execute("SELECT label,id FROM seats WHERE auditorium_id=?", (auditorium_id,)))
    db.executemany(
        "INSERT INTO showtime_seats(showtime_id,seat_id,status) VALUES (?,?,?)",
        ((showtime_id, ids[label], "unavailable" if label in blocked else "available")
         for label in labels),
    )
    return len(labels)


def _records(payload, table):
    rows = payload.get(table)
    _require(isinstance(rows, list) and rows, table)
    seen = set()
    for row in rows:
        _require(isinstance(row, dict), table)
        _require(row.get("source", payload["source"]) == payload["source"], table + ".source")
        if table != "showtimes":
            key = _text(row.get("id"), table + ".id")
            _require(key.startswith("sim-") and key not in seen, table + ".id")
            seen.add(key)
        yield row


def require_distinct_auditorium(db, cinema_id, name, current_id=None):
    """Call under the writer lock. Inactive IDs can still own paid or held seats."""
    key = name.strip()
    rows = db.execute("SELECT id,name FROM auditoriums WHERE cinema_id=? ORDER BY id",
                      (cinema_id,))
    for row in rows:
        if row["id"] != current_id and row["name"].strip() == key:
            fail(409, "auditorium_conflict",
                 f"此館已有同名影廳（編號 {row['id']}，含停用紀錄）。請核對影廳編號，"
                 "沿用原廳或確認為不同影廳後更正名稱。")


def _entity(db, counts, table, source, external_id, **values):
    # Table and column names come only from explicit call sites, never the catalog.
    keys = dict(source=source, external_id=external_id)
    if table == "showtimes":
        keys["cinema_id"] = values.pop("cinema_id")
    where = " AND ".join(f"{column}=?" for column in keys)
    existing = db.execute(f"SELECT * FROM {table} WHERE {where}", tuple(keys.values())).fetchone()
    if existing:
        for column in ("cinema_id", "movie_id", "auditorium_id", "starts_at", "version"):
            if column in values:
                _require(existing[column] == values[column], table + "." + column)
        return existing["id"]
    if table == "auditoriums":
        require_distinct_auditorium(db, values["cinema_id"], values["name"])
    fields = {**keys, **values}
    placeholders = ",".join("?" for _ in fields)
    row = db.execute(f"INSERT INTO {table} ({','.join(fields)}) VALUES ({placeholders})",
                     tuple(fields.values()))
    counts[table] += 1
    return row.lastrowid


def _save_show(db, counts, show, source, cinemas, halls, movies, seen):
    _require(show["source"] == source, "showtimes.source")
    cinema = cinemas[show["cinema_id"]]
    hall, owner, layout = halls[show["auditorium_id"]]
    _require(owner == cinema, "showtimes.cinema_id")
    movie = movies[show["movie_id"]]
    starts = _timestamp(show["starts_at"], "starts_at")
    version = _text(show["version"], "version")
    external_id = show.get("id")
    fallback = json.dumps([show["auditorium_id"], show["movie_id"], version, starts])
    if external_id is None or external_id == "":
        external_id = fallback
    else:
        _require(_text(external_id, "showtimes.id").startswith("sim-"), "showtimes.id")

    slot = slot_key(hall, starts)
    if slot in seen:
        slot_conflict()
    seen.add(slot)
    known = db.execute("SELECT id FROM showtimes WHERE source=? AND cinema_id=? AND external_id=?",
                       (source, cinema, external_id)).fetchone()
    # An administrator's edit outranks the catalog. Any other mismatch is still rejected.
    edited = known and db.execute(
        "SELECT 1 FROM audit_logs WHERE action='admin.showtimes.patch' AND detail LIKE ? LIMIT 1",
        (f"id={known['id']},%",)).fetchone()
    # Reconcile a missing ID with a named screening in either import order.
    existing = [] if known else db.execute(
        "SELECT id,external_id,movie_id,version FROM showtimes WHERE source=? AND cinema_id=? "
        "AND auditorium_id=? AND starts_at=? AND external_id IS NOT NULL",
        (source, cinema, hall, starts),
    ).fetchall()
    if existing:
        if len(existing) != 1:
            slot_conflict()
        row = existing[0]
        if row["movie_id"] != movie or row["version"] != version:
            slot_conflict()
        if external_id == fallback:
            external_id = row["external_id"]
        elif row["external_id"] == fallback:
            db.execute("UPDATE showtimes SET external_id=? WHERE id=?", (external_id, row["id"]))
        elif row["external_id"] != external_id:
            slot_conflict()

    extra = show.get("surcharge", 0)
    _require(type(extra) is int and extra >= 0, "surcharge")
    prices = show.get("prices")
    unavailable = show.get("unavailable")
    seat_status = show.get("seat_status", "ok")
    price_status = show.get("price_status", "ok")
    for status in (seat_status, price_status):
        _require(status in ("ok", "unpublished", "read_failed", "stopped_same_host"), "status")
    sid = known["id"] if edited else _entity(
        db, counts, "showtimes", source, external_id, cinema_id=cinema,
        auditorium_id=hall, movie_id=movie, starts_at=starts, version=version,
        surcharge=extra, seat_status=seat_status, price_status=price_status)

    if price_status == "ok":
        _require(isinstance(prices, dict) and prices, "prices")
        for name, amount in prices.items():
            _text(name, "prices")
            _require(type(amount) is int and amount > extra, "prices")
        if not db.execute("SELECT 1 FROM ticket_prices WHERE showtime_id=?", (sid,)).fetchone():
            # The supplied prices already include the surcharge.
            db.executemany("INSERT INTO ticket_prices(showtime_id,name,amount) VALUES (?,?,?)",
                           ((sid, name, amount) for name, amount in prices.items()))
            db.execute("UPDATE showtimes SET price_status='ok',surcharge=? WHERE id=?", (extra, sid))
            counts["ticket_prices"] += len(prices)
    else:
        _require(prices in (None, {}), "prices")

    if seat_status == "ok":
        if db.execute("SELECT 1 FROM seat_snapshots WHERE showtime_id=?", (sid,)).fetchone():
            _blocked(unavailable, validate_layout(layout))
            _timestamp(show["captured_at"], "captured_at")
        else:
            counts["showtime_seats"] += create_snapshot(
                db, sid, hall, show["captured_at"], layout, unavailable)
            counts["seat_snapshots"] += 1
            db.execute("UPDATE showtimes SET seat_status='ok' WHERE id=?", (sid,))
    else:
        _require(unavailable in (None, []), "unavailable")
    return sid


def import_catalog(db, now, payload):
    """Return inserted counts. Missing or rejected rows abort the caller's transaction."""
    _require(isinstance(payload, dict) and payload.get("schema_version") == "4.1", "schema_version")
    source = payload.get("source")
    _require(source == "simulated", "source")
    counts = dict(cinemas=0, auditoriums=0, movies=0, showtimes=0,
                  ticket_prices=0, seat_snapshots=0, showtime_seats=0)
    cinemas, halls, movies = {}, {}, {}
    try:
        for row in _records(payload, "cinemas"):
            cinemas[row["id"]] = _entity(db, counts, "cinemas", source, row["id"],
                                         name=_text(row["name"], "cinemas.name"))
        for row in _records(payload, "auditoriums"):
            cinema = cinemas[row["cinema_id"]]
            layout = row.get("layout", [])
            if layout != []:
                validate_layout(layout)
            hall = _entity(db, counts, "auditoriums", source, row["id"],
                           cinema_id=cinema, name=_text(row["name"], "auditoriums.name").strip(),
                           layout=json.dumps(layout))
            if layout:
                db.execute("UPDATE auditoriums SET layout=? WHERE id=? AND layout='[]'",
                           (json.dumps(layout), hall))
            halls[row["id"]] = (hall, cinema, layout)
        for row in _records(payload, "movies"):
            duration = row.get("duration_minutes")
            _require(duration is None or (type(duration) is int and 0 < duration <= 1000000),
                     "duration_minutes")
            poster = row.get("poster", "")
            _require(poster == "" or re.fullmatch(
                r"assets/[A-Za-z0-9_-][A-Za-z0-9_.-]*\.(?:png|jpe?g|webp|svg)", poster, re.I | re.ASCII), "poster")
            rating, synopsis = row.get("rating", ""), row.get("synopsis", "")
            _require(isinstance(rating, str) and isinstance(synopsis, str), "movies")
            movies[row["id"]] = _entity(
                db, counts, "movies", source, row["id"], title=_text(row["title"], "title"),
                duration_minutes=duration, poster=poster, rating=rating, synopsis=synopsis)
        seen = set()
        imported, added = set(), set()
        for show in _records(payload, "showtimes"):
            total = counts["showtimes"]
            sid = _save_show(db, counts, show, source, cinemas, halls, movies, seen)
            imported.add(sid)
            if counts["showtimes"] > total:
                added.add(sid)
        # Check the effective schedule after reconciling IDs and retaining admin edits.
        # Raising here rolls the entire batch back, including snapshots and prices.
        for owners in occupied_starts(db, now).values():
            if len(owners) > 1 and owners & imported:
                slot_conflict()
        # Only new rows claim hours. Overlaps already in an older database must not
        # stop a reimport that leaves them untouched.
        require_free_hall(db, now, added)
    except (KeyError, TypeError, OverflowError, UnicodeError, sqlite3.IntegrityError) as exc:
        reject_trigger(exc)
        fail(400, "invalid_catalog", "目錄資料缺漏、格式錯誤或關聯不一致")
    return counts
