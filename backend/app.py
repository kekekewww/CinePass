"""Local-only CinePass factory. No development server or implicit database on import."""
import hashlib
import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from flask import Flask, abort, current_app, request, send_file
from werkzeug.exceptions import HTTPException

from . import admin, auth, orders, schedule
from .catalog import import_catalog
from .posters import poster_file
from .core import (Problem, audit, body, connection, fail, reject_trigger, require_user,
                   transaction)

ROOT = Path(__file__).absolute().parent.parent
PUBLIC_FILES = frozenset({
    "index.html", "admin.html", "assets/hero.jpg",
    "css/admin.css", "css/app.css", "css/base.css", "css/history.css",
    "css/ticket.css", "css/tokens.css",
    "js/admin.js", "js/api.js", "js/app.js", "js/history.js",
    "js/seatmap.js", "js/ticket.js", "js/util.js",
})


def _local(path):
    path = Path(path)
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError("請使用不經符號連結的絕對路徑")
    return path


def _check_database(database, frontend):
    for public in {ROOT / "frontend", frontend, ROOT / "data/assets"}:
        # samefile also catches differently cased paths on macOS volumes.
        if database.is_relative_to(public) or (
            public.exists() and any(p.exists() and p.samefile(public) for p in database.parents)
        ):
            raise ValueError("CINEPASS_DB 不得位於前端或海報目錄內")
    for suffix in ("-journal", "-wal", "-shm"):
        _local(str(database) + suffix)


def _load(db, now, uid, action):
    try:
        raw = _local(current_app.config["CATALOG"]).read_bytes()
    except (OSError, ValueError):
        fail(503, "catalog_unavailable", "無法開啟本機目錄")
    fingerprint = hashlib.sha256(raw).hexdigest()
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError):
        fail(400, "invalid_catalog", "無法解析離線目錄")
    counts = import_catalog(db, now, payload)
    db.execute("INSERT INTO import_logs(user_id,created_at,digest,status,detail) VALUES(?,?,?,?,?)",
               (uid, now, fingerprint, "success", json.dumps(counts)))
    audit(db, now, uid, action, json.dumps(counts))
    return {"added": counts, "sha256": fingerprint}


def _admin_load():
    reset = request.path.endswith("/reset")
    with transaction() as (db, now):
        user = require_user(db, admin=True)
        if reset:
            if not current_app.config["DEMO"]:
                fail(403, "reset_disabled", "此資料庫未開放展示重置")
            if body() != {"confirm": "RESET DEMO"}:
                fail(400, "confirmation_required", "請明確確認重置展示資料")
        elif body():
            fail(400, "invalid_field", "僅可匯入指定的離線目錄")
        action = "admin.reset" if reset else "admin.import"
        db.execute("SAVEPOINT catalog_change")
        try:
            if reset:
                # Preserve account/session/audit history and never recycle identifiers.
                for table in ("tickets", "payments", "order_items", "showtime_seats", "orders",
                              "seat_snapshots", "ticket_prices", "showtimes", "seats",
                              "auditoriums", "cinemas", "movies"):
                    db.execute(f"DELETE FROM {table}")
            return _load(db, now, user["id"], action)
        except Problem as exc:
            db.execute("ROLLBACK TO catalog_change")
            db.execute("INSERT INTO import_logs(user_id,created_at,digest,status,detail) VALUES(?,?,?,?,?)",
                       (user["id"], now, "", "failed", exc.code))
            audit(db, now, user["id"], action + ".failed", exc.code)
            problem = exc
    raise problem


def create_app(config=None):
    app = Flask(__name__, static_folder=None)
    app.config.from_mapping(DATABASE=os.environ.get("CINEPASS_DB"), CLOCK=time.time,
                            DEMO=os.environ.get("CINEPASS_DEMO") == "1",
                            CATALOG=ROOT / "data/catalog.json", FRONTEND=ROOT / "frontend",
                            MAX_CONTENT_LENGTH=1024 * 1024)
    if config:
        app.config.update(config)
    if not app.config["DATABASE"]:
        raise ValueError("CINEPASS_DB 須指定 SQLite 絕對檔名")
    _check_database(_local(app.config["DATABASE"]), _local(app.config["FRONTEND"]))
    app.json.ensure_ascii = False
    with app.app_context():
        with closing(connection()) as db:
            db.executescript(_local(ROOT / "backend/schema.sql").read_text(encoding="utf-8"))
        with transaction() as (db, now):
            if not db.execute("SELECT 1 FROM import_logs WHERE status='success' LIMIT 1").fetchone():
                _load(db, now, None, "bootstrap")

    app.cli.add_command(auth.create_admin)
    for module in (auth, schedule, orders, admin):
        app.register_blueprint(module.bp)
    for action in ("import", "reset"):
        app.add_url_rule("/api/admin/" + action, view_func=_admin_load, methods=["POST"])

    @app.before_request
    def check_request():
        if request.path.startswith("/api/") and request.method in {"POST", "PATCH", "DELETE"}:
            if request.headers.get("Sec-Fetch-Site") == "cross-site":
                fail(403, "forbidden", "僅接受同源請求")
            if not request.is_json:
                fail(415, "json_required", "請使用 application/json")
            body()

    @app.after_request
    def headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(Problem)
    def problem(exc):
        return {"error": {"code": exc.code, "message": str(exc)}}, exc.status

    @app.errorhandler(HTTPException)
    def http_error(exc):
        return {"error": {"code": f"http_{exc.code}", "message": exc.name}}, exc.code

    @app.errorhandler(sqlite3.DatabaseError)
    def database_error(exc):
        # The transaction has already rolled back. Only a lock clears up by waiting.
        name = getattr(exc, "sqlite_errorname", "error")
        if name.startswith(("SQLITE_BUSY", "SQLITE_LOCKED")):
            app.logger.warning("SQLite %s", name)
            return {"error": {"code": "database_unavailable",
                              "message": "資料庫忙碌中，本次操作未寫入，請稍後再試"}}, 503
        try:
            reject_trigger(exc)
        except Problem as found:
            return problem(found)
        app.logger.error("SQLite %s: %s", name, exc)
        return {"error": {"code": "database_error",
                          "message": "資料庫發生錯誤，本次操作未寫入，請洽管理員"}}, 500

    @app.errorhandler(UnicodeError)
    def invalid_encoding(exc):
        return {"error": {"code": "invalid_encoding", "message": "無效字元"}}, 400

    @app.get("/health")
    def health():
        with closing(connection()) as db:
            db.execute("SELECT id FROM showtimes LIMIT 1").fetchone()
        return {"status": "ok"}

    @app.get("/data/assets/<name>")
    def poster(name):
        path = poster_file("assets/" + name)
        if path is None:
            abort(404)
        try:
            return send_file(path)
        except OSError:
            abort(404)

    @app.get("/")
    @app.get("/<path:name>")
    def frontend(name="index.html"):
        if name not in PUBLIC_FILES:
            abort(404)
        try:
            path = _local(Path(app.config["FRONTEND"]) / name)
            if path.is_file():
                return send_file(path)
        except (OSError, ValueError, RuntimeError):
            abort(404)
        abort(404)

    return app
