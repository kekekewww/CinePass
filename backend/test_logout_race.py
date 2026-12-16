"""Shared-browser logout ordering. No sockets, persisted cookies or real users."""
import json
import secrets
import sqlite3
import tempfile
import unittest
from email.message import Message
from http.cookiejar import CookieJar
from pathlib import Path
from types import SimpleNamespace
from urllib.request import Request

from .app import create_app
from .core import COOKIE


class Browser:
    """Keep the cookie jar outside Flask so response delivery can be delayed."""

    def __init__(self, app):
        self.client = app.test_client(use_cookies=False)
        self.jar = CookieJar()

    def send(self, action, payload=None, *, delay=False):
        path = "/api/auth/" + action
        req = Request("http://localhost" + path)
        self.jar.add_cookie_header(req)
        options = {} if payload is None else dict(method="POST", content_type="application/json",
                                                   data=json.dumps(payload).encode("ascii"))
        response = self.client.open(path, headers=dict(req.header_items()), **options)
        headers = Message()
        for header in response.headers.getlist("Set-Cookie"):
            headers.add_header("Set-Cookie", header)

        def deliver():
            self.jar.extract_cookies(SimpleNamespace(info=lambda: headers), req)

        if delay:
            return response, deliver
        deliver()
        return response


class LogoutRace(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="logout-", dir=Path(__file__).resolve().parent)
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "test.sqlite"
        self.app = create_app(dict(TESTING=True, DATABASE=path, DEMO=False))
        self.db = sqlite3.connect(path)
        self.addCleanup(self.db.close)
        self.browser = Browser(self.app)
        self.password = secrets.token_urlsafe()
        self.member = self.browser.send("register", self.credentials("member1"))
        self.assertEqual(self.member.status_code, 201)
        result = self.app.test_cli_runner().invoke(
            args=["create-admin", "operator"], input=(self.password + "\n") * 2)
        self.assertEqual(result.exit_code, 0)

    def credentials(self, name):
        return dict(username=name, password=self.password)

    def login(self, name):
        response = self.browser.send("login", self.credentials(name))
        self.assertEqual(response.status_code, 200)
        return response.json

    def state(self):
        return (self.db.execute("SELECT user_id FROM sessions ORDER BY rowid").fetchall(),
                self.db.execute("SELECT user_id FROM audit_logs WHERE action='auth.logout' ORDER BY id").fetchall())

    def check_logout(self, response, status, code=None):
        self.assertEqual(response.status_code, status)
        self.assertFalse(response.headers.getlist("Set-Cookie"))
        if code:
            self.assertEqual(response.json["error"]["code"], code)
        else:
            self.assertEqual(response.json, {"ok": True})

    def race(self, first, second, delayed):
        if first == "operator":
            self.login(first)
        a = self.browser.send("me").json
        self.assertEqual(a["user"]["username"], first)
        # The archived version has no tag. Replay its original {} request there.
        payload = {"session_tag": a["session_tag"]} if "session_tag" in a else {}
        if delayed:
            response, deliver = self.browser.send("logout", payload, delay=True)
        b = self.login(second)
        before = self.state()
        if delayed:
            deliver()
        else:
            response = self.browser.send("logout", payload)
        current = self.browser.send("me")
        print(json.dumps(dict(first=a["user"]["role"], second=b["user"]["role"],
                              late_response=delayed, logout=response.status_code,
                              set_cookie="Set-Cookie" in response.headers, me=current.status_code,
                              sessions_and_logout_actors_before=before, after=self.state())), flush=True)
        self.check_logout(response, 200 if delayed else 409, None if delayed else "session_changed")
        self.assertEqual(current.status_code, 200)
        self.assertTrue(current.json == b)
        self.assertEqual(self.state(), ([(b["user"]["id"],)], [(a["user"]["id"],)] if delayed else []))
        self.assertEqual(before, self.state())
        if delayed:
            self.check_logout(self.browser.send("logout", payload), 409, "session_changed")
            self.assertTrue(self.browser.send("me").json == b)
            self.assertEqual(before, self.state())

    def test_old_page_after_new_login(self):
        for first, second in (("member1", "operator"), ("operator", "member1")):
            with self.subTest(first=first):
                self.race(first, second, False)

    def test_late_logout_response(self):
        self.race("member1", "operator", True)

    def test_late_admin_logout_response(self):
        self.race("operator", "member1", True)

    def test_same_user_relogin(self):
        old = self.member.json["session_tag"]
        new = self.login("member1")
        self.assertTrue(old != new["session_tag"])
        self.check_logout(self.browser.send("logout", dict(session_tag=old)), 409, "session_changed")
        self.assertTrue(self.browser.send("me").json == new)
        self.assertEqual(self.state(), ([(new["user"]["id"],)], []))

    def test_validation_and_replay(self):
        tag = self.member.json["session_tag"]
        self.assertTrue(isinstance(tag, str) and bool(tag))
        self.assertTrue(self.browser.send("me").json == self.member.json)
        before = self.state()
        for data in ({}, {"session_tag": None}, {"session_tag": False}, {"session_tag": []},
                     {"session_tag": {}}, {"session_tag": ""}):
            self.check_logout(self.browser.send("logout", data), 400, "session_tag_required")
        for other in ("wrong", "中文", "\ud800"):
            self.check_logout(self.browser.send("logout", dict(session_tag=other)), 409, "session_changed")
        self.assertEqual(self.state(), before)
        self.assertTrue(self.browser.send("me").json == self.member.json)
        self.check_logout(self.browser.send("logout", dict(session_tag=tag)), 200)
        self.assertEqual(self.browser.send("me").status_code, 401)
        self.check_logout(self.browser.send("logout", dict(session_tag=tag)), 401, "unauthorized")
        self.assertEqual(self.state(), ([], before[0]))

    def test_other_device_and_tag_is_not_a_credential(self):
        tag = self.member.json["session_tag"]
        raw = next(c.value for c in self.browser.jar if c.name == COOKIE)
        stored = self.db.execute("SELECT digest FROM sessions").fetchone()[0]
        for value in (raw, stored):
            self.assertTrue(value not in self.member.get_data(as_text=True))
        anonymous = self.browser.client
        self.check_logout(anonymous.post("/api/auth/logout", json={"session_tag": tag}), 401, "unauthorized")
        for response, status in ((anonymous.post("/api/auth/logout"), 415),
                                 (anonymous.post("/api/auth/logout", data=b"", content_type="application/json"), 400)):
            self.assertEqual(response.status_code, status)
            self.assertFalse(response.headers.getlist("Set-Cookie"))
        self.assertEqual(anonymous.get("/api/auth/me", headers={"Cookie": COOKIE + "=" + tag}).status_code, 401)
        self.check_logout(self.browser.send("logout", dict(session_tag=stored)), 409, "session_changed")
        other = Browser(self.app)
        session = other.send("login", self.credentials("member1")).json
        self.assertTrue(tag != session["session_tag"])
        self.check_logout(other.send("logout", dict(session_tag=tag)), 409, "session_changed")
        self.check_logout(self.browser.send("logout", dict(session_tag=tag)), 200)
        self.assertTrue(other.send("me").json == session)
        self.assertEqual(self.state(), ([(session["user"]["id"],)], [(session["user"]["id"],)]))
