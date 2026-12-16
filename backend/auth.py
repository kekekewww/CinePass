import re
import secrets

import click
from flask.cli import with_appcontext
from flask import Blueprint, jsonify, request
from werkzeug.security import check_password_hash, generate_password_hash

from .core import COOKIE, Problem, audit, body, digest, fail, require_user, session_digest, transaction

bp = Blueprint("auth", __name__, url_prefix="/api/auth")
LIFETIME = 12 * 3600


def _session_tag(session_id):
    # Separate the public page marker from both the cookie and its database lookup key.
    return digest("cinepass:session-tag:v1:" + session_id)


def _credentials(username, password):
    if not isinstance(username, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", username):
        fail(400, "invalid_username", "帳號限 3 到 32 個英數字、底線、點及連字號")
    if not isinstance(password, str) or not 8 <= len(password) <= 128:
        fail(400, "invalid_password", "密碼長度須為 8 到 128 字")


def _create(db, now, username, encoded, role):
    row = db.execute(
        """INSERT INTO users(username,password_hash,role,created_at) VALUES(?,?,?,?)
           ON CONFLICT(username) DO NOTHING""", (username, encoded, role, now))
    if not row.rowcount:
        fail(409, "username_taken", "帳號已存在")
    audit(db, now, row.lastrowid, "auth.create", role)
    return dict(id=row.lastrowid, username=username, role=role)


@click.command("create-admin")
@click.argument("username")
@click.password_option()
@with_appcontext
def create_admin(username, password):
    """Create a new administrator on this database, without promoting an existing member."""
    try:
        _credentials(username, password)
        encoded = generate_password_hash(password)
        with transaction() as (db, now):
            _create(db, now, username, encoded, "admin")
    except Problem as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo("管理員已建立")


@bp.post("/register")
@bp.post("/login")
def authenticate():
    data = body()
    if set(data) != {"username", "password"}:
        fail(400, "invalid_credentials", "僅接受帳號及密碼")
    username, password = data["username"], data["password"]
    _credentials(username, password)
    register = request.path.endswith("/register")
    if register:
        encoded = generate_password_hash(password)
    else:
        # Do the expensive password check outside the reservation lock.
        with transaction() as (db, _):
            row = db.execute("SELECT id,password_hash FROM users WHERE username=?", (username,)).fetchone()
        if not row or not check_password_hash(row["password_hash"], password):
            fail(401, "login_failed", "帳號或密碼錯誤")
    with transaction() as (db, now):
        if register:
            user = _create(db, now, username, encoded, "member")
        else:
            active = db.execute(
                "SELECT id,username,role FROM users WHERE id=? AND active=1 AND password_hash=?",
                (row["id"], row["password_hash"])).fetchone()
            if not active:
                fail(401, "login_failed", "此帳號無法登入")
            user = dict(active)
        db.execute("DELETE FROM sessions WHERE digest=? OR expires_at<=?", (session_digest(), now))
        token = secrets.token_urlsafe(32)
        session_id = digest(token)
        db.execute("INSERT INTO sessions(digest,user_id,expires_at) VALUES(?,?,?)",
                   (session_id, user["id"], now + LIFETIME))
        audit(db, now, user["id"], "auth.login", "")
    response = jsonify(user=user, session_tag=_session_tag(session_id))
    response.set_cookie(COOKIE, token, max_age=LIFETIME, httponly=True, samesite="Strict")
    return response, 201 if register else 200


@bp.get("/me")
def me():
    with transaction() as (db, _):
        return {"user": dict(require_user(db)), "session_tag": _session_tag(session_digest())}


@bp.post("/logout")
def logout():
    tag = body().get("session_tag")
    with transaction() as (db, now):
        user = require_user(db)
        if not isinstance(tag, str) or not tag:
            fail(400, "session_tag_required", "請提供此頁登入時的會話標記")
        session_id = session_digest()
        if not tag.isascii() or not secrets.compare_digest(tag, _session_tag(session_id)):
            fail(409, "session_changed", "登入狀態已變更，請確認目前的帳號再操作")
        db.execute("DELETE FROM sessions WHERE digest=?", (session_id,))
        audit(db, now, user["id"], "auth.logout", "")
    # A late cookie deletion would also clear a newer login in the same browser.
    return {"ok": True}
