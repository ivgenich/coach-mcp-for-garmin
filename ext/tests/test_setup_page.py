"""Tests for setup_page (and secure_form): the browser setup page at /setup.

    cd ext && python -m unittest discover -s tests -t tests -p test_setup_page.py -v     (on the mcp 2.x venv)

Every HTTP test drives the real SDK app, MCPServer(...).streamable_http_app()
with owner_auth's and setup_page's routes, through starlette's TestClient: no
port is bound and nothing leaves the process. Garmin is test_setup_garmin's
fake class and the key check a fake function: no Garmin call, no real account.
Skipped without mcp 2.x (the standard-library leg).

Every secret, email, password, code and key is a fake value made at run time.
The tests send the session cookie by hand, so each request says exactly which
cookie it carries. Clocks are fake and only move forward.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.metadata
import logging
import os
import re
import secrets
import stat
import sys
import tempfile
import threading
import unittest
from unittest import mock
from urllib.parse import quote, urlencode

EXT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # ext/: the modules under test
sys.path.insert(0, EXT)

import auth_config
import auth_store
import garmin_guard
import garmin_notices
import setup_garmin
import setup_keys
from test_setup_garmin import FakeClock, GarminConnectAuthenticationError, Logs, World, secret_forms


def _mcp_major():
    try:
        return importlib.metadata.version("mcp").split(".", 1)[0]
    except importlib.metadata.PackageNotFoundError:
        return None


HAVE_MCP2 = _mcp_major() == "2"

if HAVE_MCP2:  # the pages need Starlette and the SDK; the standard-library leg skips every test
    import owner_auth
    import secure_form
    import setup_page
    from mcp.server.mcpserver import MCPServer
    from starlette.testclient import TestClient

PUBLIC = "https://coach.example.com"
LOCAL = "http://localhost:8080"
FORM = "application/x-www-form-urlencoded"
SETUP_CSP = "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
PAGE_HEADERS = {
    "cache-control": "no-store",
    "pragma": "no-cache",
    "x-frame-options": "DENY",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "content-security-policy": SETUP_CSP,
    "cross-origin-opener-policy": "same-origin",
    "cross-origin-resource-policy": "same-origin",
    "strict-transport-security": "max-age=31536000",
}
SAME_ORIGIN = {"Sec-Fetch-Site": "same-origin"}
POST_PATHS = auth_config.SETUP_POST_PATHS


class KeyModeLoginError(Exception):
    pass


class KeyModeRateLimited(Exception):
    pass


class FakeRestarter:
    def __init__(self):
        self.how = "manual"
        self.calls = []
        self.pending = False  # the dashboard as a fresh process shows it; the Restarting test sets it

    def after_login(self):
        self.calls.append("login")
        self.how = "self"

    def after_key(self):
        self.calls.append("key")
        self.how = "self"


@unittest.skipUnless(HAVE_MCP2, "needs mcp 2.x")
class PageCase(unittest.TestCase):
    """A fresh sign-in and setup page on their own temporary database for every test."""

    public = PUBLIC
    mode = "full"
    key_from_env = False

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="setup-page-test-")
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.db_path = os.path.join(self.tmp, "auth.sqlite")
        self.tokens = os.path.join(self.tmp, "tokens")
        iterations = mock.patch.object(auth_store, "SECRET_FP_ITERATIONS", 1000)
        iterations.start()
        self.addCleanup(iterations.stop)
        self.addCleanup(setup_keys._MASTERS.clear)
        self.addCleanup(garmin_guard.supersede_dumps, None)
        self.logs = Logs()
        logger = logging.getLogger("garmin_ext")
        level = logger.level
        logger.addHandler(self.logs)
        logger.setLevel(logging.DEBUG)
        self.addCleanup(logger.setLevel, level)
        self.addCleanup(logger.removeHandler, self.logs)
        self.clock = FakeClock()
        self.owner_secret = "TEST-ONLY-" + secrets.token_urlsafe(24)
        self.email = f"runner-{secrets.token_hex(4)}@example.com"
        self.password = "pw_" + secrets.token_urlsafe(12)
        self.code = str(secrets.randbelow(900000) + 100000)
        self.key = "gk_" + secrets.token_urlsafe(40)
        self.world = World()
        self.restarter = FakeRestarter()
        self.probed = []
        self.probe_error = None
        self.bodies = []
        self.auth, self.page = self.build()
        self.client = self.new_client()

    # --- the server -----------------------------------------------------------------------------------

    @property
    def store(self):
        return self.auth.provider.store

    def probe(self, key):
        self.probed.append(key)
        if self.probe_error is not None:
            raise self.probe_error

    def build(self, owner_secret=None):
        config = auth_config.AuthConfig(
            public_url=self.public, owner_secret=owner_secret or self.owner_secret, db_path=self.db_path
        )
        auth = owner_auth.build(config, clock=self.clock)
        self.addCleanup(auth.provider.store.close)
        page = setup_page.build(
            config,
            auth.provider.store,
            mode=self.mode,
            token_path=self.tokens,
            make_client=self.world.make,
            refresh_lock=self.world.refresh_lock,
            key_from_env=self.key_from_env,
            probe_key=self.probe,
            key_ok=lambda key: key.startswith("gk_") and len(key) >= 20,
            key_cache=os.path.join(self.tmp, "t.json"),
            login_state=lambda: "failed",
            restarter=self.restarter,
            clock=self.clock,
        )
        if page.login is not None:
            self.addCleanup(page.login.cancel)  # a waiting login's timer thread ends with the test
        return auth, page

    def new_client(self, auth=None, page=None):
        auth, page = auth or self.auth, page or self.page
        server = MCPServer("setup-page-test", auth=auth.settings, auth_server_provider=auth.provider)
        owner_auth.register_routes(server, auth)
        setup_page.register_routes(server, page)
        app = server.streamable_http_app(stateless_http=True, json_response=True)
        return TestClient(app, base_url=self.public, follow_redirects=False)

    # --- requests ---------------------------------------------------------------------------------------

    def send(self, method, path, *, cookie=None, data=None, headers=None, client=None, body=None):
        client = client or self.client
        client.cookies.clear()
        sent = dict(headers or {})
        if cookie is not None:
            sent["Cookie"] = f"{self.page.cookie_name}={cookie}"
        if data is not None:
            body = urlencode(data)
        if body is not None:
            sent.setdefault("Content-Type", FORM)
        response = client.request(method, path, headers=sent, content=body)
        # What the browser got, for the leak checks: the body and every header but Set-Cookie (the one place
        # a session id is meant to travel).
        self.bodies.append(
            response.text
            + "\n"
            + "\n".join(f"{k}: {v}" for k, v in response.headers.items() if k.lower() != "set-cookie")
        )
        return response

    def get(self, path, cookie=None, **kwargs):
        return self.send("GET", path, cookie=cookie, **kwargs)

    def post(self, path, data, cookie=None, headers=SAME_ORIGIN, **kwargs):
        return self.send("POST", path, cookie=cookie, data=data, headers=headers, **kwargs)

    def sign_in(self, secret=None, **kwargs):
        """The session cookie's value after a sign-in with the owner secret."""
        response = self.post("/setup/signin", {"username": "owner", "secret": secret or self.owner_secret}, **kwargs)
        self.assertEqual(response.status_code, 303, response.status_code)
        self.assertEqual(response.headers["location"], "/setup")
        (value,) = re.findall(re.escape(self.page.cookie_name) + r"=([A-Za-z0-9_-]+);", response.headers["set-cookie"])
        return value

    def csrf(self, cookie):
        return self.page.keys.csrf_token(auth_store.hash_secret(cookie))

    def form(self, cookie, **fields):
        return {"csrf": self.csrf(cookie), **fields}

    def garmin(self, cookie, **extra):
        return self.post(
            "/setup/garmin", self.form(cookie, garmin_email=self.email, garmin_password=self.password, **extra), cookie
        )

    def garmin_calls(self):
        return [call[0] for call in self.world.calls if call[0] != "make"]

    def write_tokens(self, text="old tokens"):
        os.makedirs(self.tokens, exist_ok=True)
        path = os.path.join(self.tokens, garmin_guard.TOKEN_FILE_NAME)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        return path

    def assert_nothing_leaked(self, *more):
        """No log line and no answer (body or header) holds a secret of this test, in any spelling."""
        logged = self.logs.text()
        answered = "\n".join(self.bodies)
        for value in (
            self.owner_secret,
            self.email,
            self.password,
            self.code,
            self.key,
            self.world.state_marker,
            self.world.token,
            *more,
        ):
            for form in secret_forms(value):
                self.assertNotIn(form, logged)
                self.assertNotIn(form, answered)


class SignIn(PageCase):
    def test_the_form_page_and_its_exact_headers(self):
        response = self.get("/setup")
        self.assertEqual(response.status_code, 200)
        for name, value in PAGE_HEADERS.items():
            self.assertEqual(response.headers.get(name), value, name)
        self.assertNotIn("set-cookie", response.headers)
        self.assertIn('<p class="host">coach.example.com</p>', response.text)
        self.assertIn('action="/setup/signin"', response.text)
        self.assertIn('name="secret" autocomplete="current-password"', response.text)
        self.assertIn('name="username" value="owner" autocomplete="username" readonly', response.text)
        for absent in ("<script", "garmin_password", "http://", "src="):
            self.assertNotIn(absent, response.text)

    def test_every_page_names_the_product_and_its_version(self):
        # The version a template user can read for a bug report: serverInfo's (ext/version.py).
        import version

        footer = '<p class="small">Coach MCP for Garmin %s</p>' % version.VERSION
        signin = self.get("/setup")
        self.assertIn("<title>Set up Coach MCP for Garmin</title>", signin.text)
        self.assertIn(footer, signin.text)
        cookie = self.sign_in()
        for path in ("/setup", "/setup/connector"):
            with self.subTest(path=path):
                self.assertIn(footer, self.get(path, cookie).text)

    def test_wrong_secret_is_403_with_one_warning_and_no_cookie(self):
        wrong = "WRONG-" + secrets.token_urlsafe(24)
        response = self.post("/setup/signin", {"username": "owner", "secret": wrong})
        self.assertEqual(response.status_code, 403)
        self.assertIn("Wrong secret.", response.text)
        self.assertNotIn("set-cookie", response.headers)
        self.assertEqual(response.headers["content-security-policy"], SETUP_CSP)
        warnings = [r.getMessage() for r in self.logs.records if r.levelno == logging.WARNING]
        self.assertEqual(warnings, ["setup: wrong owner secret from testclient"])
        self.assertEqual(self.store.list_setup_sessions(), [])
        self.assert_nothing_leaked(wrong)

    def test_sign_in_sets_the_host_cookie_and_stores_only_its_hash(self):
        response = self.post("/setup/signin", {"username": "owner", "secret": self.owner_secret})
        self.assertEqual((response.status_code, response.headers["location"]), (303, "/setup"))
        cookie = response.headers["set-cookie"]
        match = re.fullmatch(
            r"__Host-coach_setup=([A-Za-z0-9_-]{43}); Path=/; Max-Age=1800; HttpOnly; "
            r"SameSite=Strict; Secure",
            cookie,
        )
        self.assertIsNotNone(match, "cookie flags")
        self.assertEqual(response.headers["strict-transport-security"], "max-age=31536000")
        self.assertEqual(response.headers["cache-control"], "no-store")
        value = match.group(1)
        (row,) = self.store.list_setup_sessions()
        self.assertEqual(row["id_hash"], auth_store.hash_secret(value))
        self.assertEqual(row["expires_at"] - row["created_at"], 1800)
        with open(self.db_path, "rb") as handle:
            self.assertNotIn(value.encode(), handle.read())
        self.assertIn("INFO setup: signed in (session 1 of 3) from testclient", self.logs.text())
        dashboard = self.get("/setup", value)
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn("Garmin login", dashboard.text)
        self.assertIn("(this one)", dashboard.text)
        for name, expected in PAGE_HEADERS.items():
            self.assertEqual(dashboard.headers.get(name), expected, name)
        self.assert_nothing_leaked(value)

    def test_fetch_metadata_and_origin_on_the_sign_in(self):
        good = {"username": "owner", "secret": self.owner_secret}
        refused = (
            {"Sec-Fetch-Site": "cross-site"},
            {"Sec-Fetch-Site": "same-site"},
            {"Sec-Fetch-Site": "none"},
            {"Sec-Fetch-Site": "cross-site", "Origin": PUBLIC},
            {},
            {"Origin": "null"},
            {"Origin": "https://evil.example.com"},
            {"Origin": "http://coach.example.com"},
            {"Origin": PUBLIC + ":8443"},
            {"Origin": "https://sub.coach.example.com"},
        )
        for headers in refused:
            with self.subTest(headers=headers):
                response = self.post("/setup/signin", good, headers=headers)
                self.assertEqual(response.status_code, 403)
                self.assertNotIn("set-cookie", response.headers)
        self.assertEqual(self.store.list_setup_sessions(), [])
        # No Sec-Fetch-Site (an old browser): the Origin header must be PUBLIC_URL's origin, whatever Host says.
        self.sign_in(headers={"Origin": PUBLIC, "Host": "evil.example.com", "X-Forwarded-Host": "evil.example.com"})
        self.sign_in(headers={"Origin": PUBLIC + ":443/"})

    def test_only_a_small_plain_form(self):
        ok = urlencode({"username": "owner", "secret": self.owner_secret})
        big = self.send("POST", "/setup/signin", headers=SAME_ORIGIN, body=ok + "&pad=" + "x" * 8200)
        self.assertEqual(big.status_code, 413)
        json_post = self.send(
            "POST", "/setup/signin", body=ok, headers={**SAME_ORIGIN, "Content-Type": "application/json"}
        )
        self.assertEqual(json_post.status_code, 400)
        many = self.send("POST", "/setup/signin", headers=SAME_ORIGIN, body=ok + "".join(f"&f{i}=1" for i in range(10)))
        self.assertEqual(many.status_code, 400)
        self.assertEqual(self.store.list_setup_sessions(), [])

    def test_an_unknown_cookie_is_ignored_never_adopted(self):
        planted = secrets.token_urlsafe(32)
        self.assertIn('action="/setup/signin"', self.get("/setup", planted).text)
        issued = self.sign_in(cookie=planted)
        self.assertNotEqual(issued, planted)
        self.assertIn('action="/setup/signin"', self.get("/setup", planted).text)
        for junk in ("short", "x" * 200, "a b", "../../etc"):
            self.assertIn('action="/setup/signin"', self.get("/setup", junk).text)

    def test_a_session_ends_30_minutes_after_sign_in_and_is_never_extended(self):
        cookie = self.sign_in()
        self.clock.advance(1799)
        self.assertIn("Sign out everywhere", self.get("/setup", cookie).text)  # using it does not extend it
        self.clock.advance(1)
        self.assertIn('action="/setup/signin"', self.get("/setup", cookie).text)
        self.assertEqual(self.post("/setup/cancel", self.form(cookie), cookie).status_code, 403)

    def test_a_fourth_session_ends_the_oldest_and_its_waiting_login(self):
        self.world.mfa = True
        first = self.sign_in()
        self.assertEqual(self.garmin(first).status_code, 200)
        self.assertEqual(self.page.login.codes_left(auth_store.hash_secret(first)), 3)
        others = []
        for _ in range(3):
            self.clock.advance(1)
            others.append(self.sign_in())
        self.assertEqual(len(self.store.list_setup_sessions()), 3)
        self.assertIn('action="/setup/signin"', self.get("/setup", first).text)
        self.assertIsNone(self.page.login._pending)
        for cookie in others:
            self.assertIn("Sign out everywhere", self.get("/setup", cookie).text)

    def test_signing_in_again_replaces_the_browsers_session(self):
        first = self.sign_in()
        second = self.sign_in(cookie=first)
        self.assertNotEqual(first, second)
        self.assertEqual([row["id_hash"] for row in self.store.list_setup_sessions()], [auth_store.hash_secret(second)])

    def test_a_changed_owner_secret_ends_every_session(self):
        cookie = self.sign_in()
        token = self.csrf(cookie)
        new_secret = "TEST-ONLY-" + secrets.token_urlsafe(24)
        setup_keys._MASTERS.clear()
        auth, page = self.build(owner_secret=new_secret)
        client = self.new_client(auth, page)
        self.assertIn('action="/setup/signin"', self.get("/setup", cookie, client=client).text)
        self.assertEqual(auth.provider.store.list_setup_sessions(), [])
        self.assertFalse(page.keys.csrf_ok(auth_store.hash_secret(cookie), token))

    def test_wrong_secrets_are_counted_for_the_dashboard(self):
        for _ in range(3):
            self.post("/setup/signin", {"secret": "nope"})
        cookie = self.sign_in()
        self.assertIn(
            "Wrong owner secrets typed on this page in the last hour: 3, from 1 address.",
            self.get("/setup", cookie).text,
        )
        self.clock.advance(3600)
        with mock.patch.object(setup_page.log, "warning") as warning:
            self.get("/setup")
        warning.assert_not_called()  # nothing in the last hour: no summary


class GarminCalls(PageCase):
    """The dashboard's "Garmin calls" block: the call guard's record of the last outcomes (garmin_notices)."""

    def test_nothing_recorded_yet(self):
        cookie = self.sign_in()
        text = self.get("/setup", cookie).text
        self.assertIn("<h2>Garmin calls</h2>", text)
        self.assertIn("No Garmin call recorded yet.", text)

    def test_a_failing_login_shows_as_a_warning(self):
        now = self.clock()
        self.page.outcomes = lambda: garmin_notices.Outcomes(now - 7200, now - 60, "login")
        cookie = self.sign_in()
        text = self.get("/setup", cookie).text
        self.assertIn("Last Garmin success: ", text)
        self.assertIn("Garmin login missing or expired", text)
        self.assertIn('<p class="warn">The last Garmin call failed. Log in to Garmin again', text)
        self.assert_nothing_leaked()

    def test_a_working_call_after_a_failure_is_no_warning(self):
        now = self.clock()
        self.page.outcomes = lambda: garmin_notices.Outcomes(now - 10, now - 60, "rate_limited")
        cookie = self.sign_in()
        text = self.get("/setup", cookie).text
        self.assertIn("Garmin rate limit", text)
        self.assertNotIn("The last Garmin call failed", text)

    def test_a_rate_limit_older_than_its_pause_is_no_warning(self):
        # Review 1.4.1 C4: the guard lets calls through again 15 minutes after a rate limit.
        now = self.clock()
        self.page.outcomes = lambda: garmin_notices.Outcomes(now - 5 * 3600, now - 3 * 3600, "guard_pause")
        cookie = self.sign_in()
        text = self.get("/setup", cookie).text
        self.assertIn('<p class="small">Last Garmin failure: ', text)
        self.assertIn("calls paused by the server", text)
        self.assertNotIn("The last Garmin call failed", text)
        self.assertNotIn("Wait: the pause", text)

    def test_a_broken_record_never_breaks_the_page(self):
        def broken():
            raise RuntimeError("no")

        self.page.outcomes = broken
        cookie = self.sign_in()
        response = self.get("/setup", cookie)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("Garmin calls", response.text)


class KeyModeGarminCalls(GarminCalls):
    mode = "key"


class LoopbackHttp(PageCase):
    public = LOCAL

    def test_a_local_run_gets_a_plain_cookie_and_no_hsts(self):
        response = self.post("/setup/signin", {"secret": self.owner_secret})
        self.assertEqual(response.status_code, 303)
        self.assertRegex(
            response.headers["set-cookie"],
            r"^coach_setup=[A-Za-z0-9_-]{43}; Path=/; Max-Age=1800; HttpOnly; SameSite=Strict$",
        )
        self.assertNotIn("strict-transport-security", response.headers)
        self.assertNotIn("strict-transport-security", self.get("/setup").headers)
        self.assertEqual(
            self.post(
                "/setup/signin", {"secret": self.owner_secret}, headers={"Origin": "http://localhost:8081"}
            ).status_code,
            403,
        )


class PostChecks(PageCase):
    def test_every_post_needs_a_session(self):
        for path in POST_PATHS[1:]:
            with self.subTest(path=path):
                response = self.post(path, {"csrf": "x"})
                self.assertEqual(response.status_code, 403)
                self.assertIn("Your setup session ended.", response.text)
        self.assertEqual(self.world.calls, [])

    def test_csrf_missing_wrong_or_from_another_session(self):
        cookie, other = self.sign_in(), self.sign_in()
        for path in POST_PATHS[1:]:
            for token in (None, "", "0" * 64, self.csrf(other), auth_store.hash_secret(cookie), cookie):
                with self.subTest(path=path, token=(token or "")[:6]):
                    data = {"garmin_email": self.email, "garmin_password": self.password, "mfa_code": self.code}
                    if token is not None:
                        data["csrf"] = token
                    response = self.post(path, data, cookie)
                    self.assertEqual(response.status_code, 403)
                    self.assertIn("is refused", response.text)
        self.assertEqual(self.world.calls, [])
        self.assertEqual(len(self.store.list_setup_sessions()), 2)  # nobody was signed out

    def test_a_valid_token_from_another_site_is_still_refused(self):
        cookie = self.sign_in()
        for headers in (
            {"Sec-Fetch-Site": "cross-site"},
            {"Sec-Fetch-Site": "same-site"},
            {"Sec-Fetch-Site": "none"},
            {},
            {"Origin": "null"},
            {"Origin": "https://evil.example.com"},
        ):
            for path in POST_PATHS[1:]:
                with self.subTest(headers=headers, path=path):
                    response = self.post(path, self.form(cookie), cookie, headers=headers)
                    self.assertEqual(response.status_code, 403)
        self.assertEqual(len(self.store.list_setup_sessions()), 1)
        self.assertEqual(self.world.calls, [])

    def test_get_does_not_reach_a_post_route_and_post_not_a_page(self):
        cookie = self.sign_in()
        for path in POST_PATHS:
            self.assertEqual(self.get(path, cookie).status_code, 405, path)
        for path in auth_config.SETUP_GET_PATHS:
            self.assertEqual(self.post(path, self.form(cookie), cookie).status_code, 405, path)

    def test_sign_out_ends_the_session_and_expires_the_cookie(self):
        cookie, other = self.sign_in(), self.sign_in()
        response = self.post("/setup/signout", self.form(cookie), cookie)
        self.assertEqual((response.status_code, response.headers["location"]), (303, "/setup"))
        self.assertRegex(response.headers["set-cookie"], r"^__Host-coach_setup=; Path=/; Max-Age=0; HttpOnly; ")
        self.assertIn('action="/setup/signin"', self.get("/setup", cookie).text)
        self.assertIn("Sign out everywhere", self.get("/setup", other).text)

    def test_sign_out_everywhere_ends_all_sessions_and_a_waiting_login(self):
        self.world.mfa = True
        cookie, other = self.sign_in(), self.sign_in()
        self.garmin(other)
        self.assertIsNotNone(self.page.login._pending)
        self.assertEqual(self.post("/setup/signout-all", self.form(cookie), cookie).status_code, 303)
        self.assertEqual(self.store.list_setup_sessions(), [])
        self.assertIsNone(self.page.login._pending)

    def test_a_handler_failure_is_a_fixed_page_and_a_class_name_in_the_log(self):
        cookie = self.sign_in()
        with mock.patch.object(self.store, "list_setup_sessions", side_effect=RuntimeError("boom " + self.email)):
            response = self.get("/setup", cookie)
        self.assertEqual(response.status_code, 500)
        self.assertIn("could not finish this request", response.text)
        self.assertEqual(response.headers["content-security-policy"], SETUP_CSP)
        self.assertIn("ERROR setup: the page failed (RuntimeError)", self.logs.text())
        self.assert_nothing_leaked()


class OtherRoutesIgnoreTheCookie(PageCase):
    def test_mcp_and_consent_do_not_take_a_setup_session(self):
        cookie = self.sign_in()
        with self.new_client() as client:
            mcp = self.send(
                "POST",
                "/mcp",
                cookie=cookie,
                client=client,
                body="{}",
                headers={"Content-Type": "application/json", "Accept": "application/json"},
            )
        self.assertEqual(mcp.status_code, 401)
        consent = self.get("/consent", cookie)
        self.assertEqual(consent.status_code, 400)
        self.assertIn("expired or was already used", consent.text)

    def test_each_page_refuses_the_other_pages_form(self):
        cookie = self.sign_in()
        # The setup sign-in form (and a setup session) posted to /consent approves nothing.
        consent = self.post(
            "/consent",
            {"username": "owner", "secret": self.owner_secret, "action": "approve", "csrf": self.csrf(cookie)},
            cookie,
        )
        self.assertEqual(consent.status_code, 400)
        self.assertIn("expired or was already used", consent.text)
        # The consent form's fields posted to a setup route do nothing without the session's token.
        setup = self.post(
            "/setup/garmin", {"req": "x", "username": "owner", "secret": self.owner_secret, "action": "approve"}, cookie
        )
        self.assertEqual(setup.status_code, 403)
        self.assertEqual(self.world.calls, [])
        # The consent page has no form-action; the setup page pins it to this server.
        self.assertNotIn("form-action", consent.headers["content-security-policy"])
        self.assertNotIn("cross-origin-opener-policy", consent.headers)


class GarminLoginFromThePage(PageCase):
    def test_first_login_needs_no_step_up_and_writes_the_tokens(self):
        cookie = self.sign_in()
        page = self.get("/setup", cookie).text
        self.assertIn('name="garmin_email" autocomplete="off"', page)
        self.assertIn('name="garmin_password" autocomplete="off"', page)
        self.assertNotIn('name="owner_secret"', page)
        self.assertIn("Garmin is not connected yet", page)
        response = self.garmin(cookie)
        self.assertEqual((response.status_code, response.headers["location"]), (303, "/setup/done"))
        path = os.path.join(self.tokens, garmin_guard.TOKEN_FILE_NAME)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(self.restarter.calls, ["login"])
        self.assertEqual(
            self.world.calls, [("make", self.email, self.password), ("login", self.email, self.password, True)]
        )
        done = self.get("/setup/done", cookie)
        self.assertEqual(done.status_code, 200)
        self.assertIn('<meta http-equiv="refresh" content="8;url=/setup">', done.text)
        self.assertEqual(done.headers["content-security-policy"], SETUP_CSP)
        self.assert_nothing_leaked(cookie)

    def test_password_then_code(self):
        self.world.mfa = True
        cookie = self.sign_in()
        response = self.garmin(cookie)
        self.assertEqual(response.status_code, 200)
        self.assertIn('name="mfa_code" autocomplete="one-time-code" inputmode="numeric"', response.text)
        self.assertIn('action="/setup/cancel"', response.text)
        self.assertNotIn("garmin_password", response.text)
        self.assertEqual(sorted(os.listdir(self.tmp)), ["auth.sqlite"])  # nothing on disk between the steps
        self.assertIn('name="mfa_code"', self.get("/setup", cookie).text)  # a reload keeps the code form
        other = self.sign_in()
        self.assertNotIn('name="mfa_code"', self.get("/setup", other).text)
        self.assertEqual(self.post("/setup/mfa", self.form(other, mfa_code=self.code), other).status_code, 400)
        response = self.post("/setup/mfa", self.form(cookie, mfa_code=self.code), cookie)
        self.assertEqual((response.status_code, response.headers["location"]), (303, "/setup/done"))
        self.assertEqual(self.world.calls[-1], ("resume", self.code))
        self.assertEqual(self.restarter.calls, ["login"])
        self.assert_nothing_leaked(cookie, other)

    def test_wrong_code_then_cancel(self):
        self.world.mfa = True
        self.world.code_errors = [GarminConnectAuthenticationError("no")]
        cookie = self.sign_in()
        self.garmin(cookie)
        response = self.post("/setup/mfa", self.form(cookie, mfa_code=self.code), cookie)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Garmin did not accept this code. Tries left: 2.", response.text)
        response = self.post("/setup/cancel", self.form(cookie), cookie)
        self.assertEqual((response.status_code, response.headers["location"]), (303, "/setup"))
        self.assertIsNone(self.page.login._pending)
        self.assertIn('name="garmin_password"', self.get("/setup", cookie).text)

    def test_replacing_a_working_login_needs_the_owner_secret_again(self):
        path = self.write_tokens()
        cookie = self.sign_in()
        self.assertIn('name="owner_secret" autocomplete="current-password"', self.get("/setup", cookie).text)
        for extra in ({}, {"owner_secret": ""}, {"owner_secret": "WRONG-" + secrets.token_urlsafe(24)}):
            response = self.garmin(cookie, **extra)
            self.assertEqual(response.status_code, 403)
            self.assertIn("needs the owner secret again", response.text)
        self.assertEqual(self.world.calls, [])
        self.assertEqual(self.store.setup_attempt_times(setup_garmin.KIND_LOGIN, 0), [])
        self.assertEqual(
            [r.getMessage() for r in self.logs.records if r.levelno == logging.WARNING],
            ["setup: step-up refused from testclient"] * 3,
        )
        self.assertIn("Sign out everywhere", self.get("/setup", cookie).text)  # the session stays
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "old tokens")
        response = self.garmin(cookie, owner_secret=self.owner_secret)
        self.assertEqual(response.status_code, 303)
        with open(path, encoding="utf-8") as handle:
            self.assertIn(self.world.token, handle.read())
        self.assert_nothing_leaked(cookie)

    def test_a_failed_login_keeps_the_old_tokens(self):
        path = self.write_tokens()
        self.world.login_error = GarminConnectAuthenticationError("no " + self.email)
        cookie = self.sign_in()
        response = self.garmin(cookie, owner_secret=self.owner_secret)
        self.assertEqual(response.status_code, 400)
        self.assertIn("Garmin did not accept this email and password.", response.text)
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "old tokens")
        self.assertEqual(self.restarter.calls, [])
        self.assertIn("The last Garmin login from this page: Garmin did not accept", self.get("/setup", cookie).text)
        self.assert_nothing_leaked(cookie)

    def test_the_owner_secret_typed_as_the_garmin_password_never_reaches_garmin(self):
        cookie = self.sign_in()
        response = self.post(
            "/setup/garmin", self.form(cookie, garmin_email=self.email, garmin_password=self.owner_secret), cookie
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("This looks like the owner secret, not your Garmin password.", response.text)
        response = self.post(
            "/setup/garmin", self.form(cookie, garmin_email="owner", garmin_password=self.password), cookie
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.world.calls, [])
        self.assertEqual(self.store.setup_attempt_times(setup_garmin.KIND_LOGIN, 0), [])
        self.assert_nothing_leaked(cookie)

    def test_the_per_server_cap_answers_429_without_a_garmin_call(self):
        self.world.login_error = GarminConnectAuthenticationError("no")
        cookie = self.sign_in()
        self.assertEqual([self.garmin(cookie).status_code for _ in range(4)], [400, 400, 400, 429])
        self.assertEqual(self.garmin_calls(), ["login"] * 3)
        self.assertIn("Too many Garmin login tries from this page.", self.bodies[-1])

    def test_a_request_that_gives_up_leaves_the_login_running_and_locked(self):
        self.world.gate = threading.Event()
        self.addCleanup(self.world.gate.set)
        self.page.step_timeout = 0.05
        cookie = self.sign_in()
        # 303 to the dashboard, never an answer to the POST: a reload must not send the form again.
        response = self.garmin(cookie)
        self.assertEqual((response.status_code, response.headers["location"]), (303, "/setup"))
        self.assertTrue(self.page.login.running())
        dashboard = self.get("/setup", cookie).text
        self.assertIn("A Garmin login is already running.", dashboard)
        self.assertNotIn('name="garmin_password"', dashboard)
        busy = self.garmin(cookie)
        self.assertEqual((busy.status_code, busy.headers["location"]), (303, "/setup"))
        self.assertEqual(self.garmin_calls(), ["login"])  # no second Garmin call
        self.world.gate.set()
        for _ in range(200):
            if not self.page.login.running():
                break
            threading.Event().wait(0.01)
        self.assertFalse(self.page.login.running())
        # The thread finished the login by itself: tokens written, restart asked for once.
        self.assertTrue(os.path.exists(os.path.join(self.tokens, garmin_guard.TOKEN_FILE_NAME)))
        self.assertEqual(self.restarter.calls, ["login"])

    def test_a_login_waiting_for_another_sessions_code_is_answered_without_a_reload_hint(self):
        self.world.mfa = True
        first = self.sign_in()
        self.garmin(first)
        other = self.sign_in()
        response = self.garmin(other)
        self.assertEqual(response.status_code, 409)
        self.assertIn(setup_garmin.TEXT_BUSY_OTHER, response.text.replace("&#x27;", "'"))
        self.assertNotIn("reload", response.text.lower())
        self.assertEqual(self.garmin_calls(), ["login"])

    def test_done_and_connector_need_a_session(self):
        for path in ("/setup/done", "/setup/connector"):
            response = self.get(path)
            self.assertEqual((response.status_code, response.headers["location"]), (303, "/setup"))
        response = self.get("/setup/done", secrets.token_urlsafe(32))
        self.assertEqual(response.status_code, 303)

    def test_the_old_process_says_restarting_until_the_new_one_answers(self):
        # A first login: entrypoint.sh's watcher restarts the server up to 15 s after the token write, so the
        # "connected" page's reload can land on the old process, which never loads the new tokens.
        self.restarter.how, self.restarter.pending = "watcher", True
        cookie = self.sign_in()
        done = self.get("/setup/done", cookie).text
        self.assertIn('<meta http-equiv="refresh" content="20;url=/setup">', done)
        self.assertIn("that takes about 30 seconds", done)
        page = self.get("/setup", cookie).text
        self.assertIn("The server is restarting to load the new Garmin credentials", page)
        self.assertIn('<meta http-equiv="refresh" content="5;url=/setup">', page)
        self.assertNotIn("<form", page)
        self.assertNotIn("Log in again", page)
        self.page.login_state = lambda: "ready"  # the new process would not be pending; a ready one is done
        self.assertIn("Garmin login", self.get("/setup", cookie).text)
        self.restarter.how = "self"
        self.page.login_state = lambda: "failed"
        self.assertIn("that takes a few seconds", self.get("/setup", cookie).text)
        self.assertIn('content="8;url=/setup"', self.get("/setup/done", cookie).text)

    def test_the_done_page_without_a_supervisor_says_restart_by_hand(self):
        cookie = self.sign_in()
        done = self.get("/setup/done", cookie)
        self.assertNotIn("http-equiv", done.text)
        self.assertIn("Restart the server now", done.text)

    def test_the_key_route_is_not_for_full_mode(self):
        cookie = self.sign_in()
        response = self.post("/setup/key", self.form(cookie, garmin_key=self.key), cookie)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.probed, [])
        self.assertIn("Use a Personal API key instead", self.get("/setup", cookie).text)


class KeyMode(PageCase):
    mode = "key"

    def setUp(self):
        super().setUp()
        self.folder = os.path.join(self.tmp, "setup")

    def store_key(self, cookie, **extra):
        return self.post("/setup/key", self.form(cookie, garmin_key=self.key, lifetime="90", **extra), cookie)

    def test_store_a_key(self):
        cookie = self.sign_in()
        page = self.get("/setup", cookie).text
        self.assertIn('type="password" name="garmin_key" autocomplete="off"', page)
        self.assertNotIn('name="owner_secret"', page)
        self.assertIn("Log in with your Garmin password instead", page)
        with open(os.path.join(self.tmp, "t.json"), "w", encoding="ascii") as handle:
            handle.write("the old key's token")
        response = self.store_key(cookie)
        self.assertEqual((response.status_code, response.headers["location"]), (303, "/setup/done"))
        self.assertEqual(self.probed, [self.key])
        self.assertEqual(setup_keys.load_key(self.page.keys, self.folder), self.key)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.folder, "garmin-key.sealed")).st_mode), 0o600)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "t.json")))
        self.assertEqual(self.restarter.calls, ["key"])
        self.assertEqual(len(self.store.setup_attempt_times(setup_garmin.KIND_KEY, 0)), 1)
        page = self.get("/setup", cookie).text
        self.assertIn("You said this key expires on", page)
        self.assertIn('name="owner_secret"', page)
        self.assert_nothing_leaked(cookie)

    def test_a_key_garmin_refuses_is_not_stored(self):
        self.probe_error = KeyModeLoginError("refused " + self.key)
        cookie = self.sign_in()
        response = self.store_key(cookie)
        self.assertEqual(response.status_code, 400)
        self.assertIn("Garmin refused this key.", response.text)
        self.probe_error = ConnectionError("down")
        self.assertIn("Garmin did not answer, so the key could not be checked.", self.store_key(cookie).text)
        self.assertFalse(setup_keys.has_stored_key(self.folder))
        self.assertEqual(self.restarter.calls, [])
        self.assertIn("WARNING setup: the key check failed (KeyModeLoginError)", self.logs.text())
        self.assert_nothing_leaked(cookie)

    def test_a_value_that_is_no_key_is_never_sent(self):
        cookie = self.sign_in()
        for value in ("", "short", self.owner_secret):
            response = self.post("/setup/key", self.form(cookie, garmin_key=value), cookie)
            self.assertEqual(response.status_code, 400)
        self.assertEqual(self.probed, [])
        self.assertEqual(self.store.setup_attempt_times(setup_garmin.KIND_KEY, 0), [])

    def test_replacing_a_stored_key_needs_the_owner_secret_again(self):
        cookie = self.sign_in()
        self.store_key(cookie)
        first = self.key
        self.key = "gk_" + secrets.token_urlsafe(40)
        self.assertEqual(self.store_key(cookie).status_code, 403)
        self.assertEqual(self.store_key(cookie, owner_secret="WRONG-" + "x" * 30).status_code, 403)
        self.assertEqual(self.probed, [first])
        self.assertEqual(setup_keys.load_key(self.page.keys, self.folder), first)
        self.assertEqual(self.store_key(cookie, owner_secret=self.owner_secret).status_code, 303)
        self.assertEqual(setup_keys.load_key(self.page.keys, self.folder), self.key)
        self.assert_nothing_leaked(cookie, first)

    def test_key_checks_are_capped_and_stop_with_a_garmin_rate_limit(self):
        self.probe_error = ConnectionError("down")
        cookie = self.sign_in()
        self.assertEqual([self.store_key(cookie).status_code for _ in range(6)], [400] * 5 + [429])
        self.assertEqual(len(self.probed), 5)
        self.clock.advance(1000)
        events = []
        self.page.on_rate_limit = lambda: events.append("rate_limit")
        self.probe_error = KeyModeRateLimited("429")
        closed = self.store_key(cookie)
        self.assertEqual(closed.status_code, 429)
        self.assertIn("Garmin is limiting logins for this account.", closed.text)
        self.assertEqual(
            len(self.store.setup_attempt_times(setup_garmin.KIND_LOGIN, 0, setup_garmin.OUT_RATE_LIMITED)), 1
        )
        self.assertEqual(events, ["rate_limit"])
        self.assertIn("WARNING setup: Garmin rate limit at the key check; page logins closed until", self.logs.text())
        self.assertEqual((len(self.probed), self.store_key(cookie).status_code), (6, 429))
        self.assertEqual(len(self.probed), 6)  # the stop holds: no second check
        self.assertIn("The last key check from this page: Garmin is limiting logins", self.get("/setup", cookie).text)

    def test_a_key_check_that_outlives_the_request_shows_on_the_dashboard(self):
        gate, started = threading.Event(), threading.Event()
        self.addCleanup(gate.set)
        self.probe_error = ConnectionError("down")
        probe = self.page.probe_key

        def slow(key):
            started.set()
            gate.wait(10)
            probe(key)

        self.page.probe_key = slow
        self.page.step_timeout = 0.05
        cookie = self.sign_in()
        response = self.store_key(cookie)
        self.assertEqual((response.status_code, response.headers["location"]), (303, "/setup"))
        self.assertTrue(started.wait(5))
        dashboard = self.get("/setup", cookie).text
        self.assertIn(setup_page.TEXT_KEY_BUSY, dashboard)
        self.assertNotIn('name="garmin_key"', dashboard)
        busy = self.store_key(cookie)
        self.assertEqual((busy.status_code, busy.headers["location"]), (303, "/setup"))
        gate.set()
        for _ in range(200):
            if not self.page.key_lock.locked():
                break
            threading.Event().wait(0.01)
        self.assertFalse(self.page.key_lock.locked())
        self.assertEqual(self.probed, [self.key])  # one check, no second
        dashboard = self.get("/setup", cookie).text
        self.assertIn("The last key check from this page: Garmin did not answer", dashboard)
        self.assertIn('name="garmin_key"', dashboard)
        self.assert_nothing_leaked(cookie)

    def test_the_garmin_login_routes_are_not_for_key_mode(self):
        cookie = self.sign_in()
        for path in ("/setup/garmin", "/setup/mfa"):
            self.assertEqual(self.post(path, self.form(cookie), cookie).status_code, 409)
        self.assertEqual(self.post("/setup/cancel", self.form(cookie), cookie).status_code, 303)
        self.assertEqual(self.world.calls, [])

    def test_the_expiry_warning_at_startup(self):
        cookie = self.sign_in()
        self.post("/setup/key", self.form(cookie, garmin_key=self.key, lifetime="30"), cookie)
        self.clock.advance(22 * 86400)
        with mock.patch.object(setup_page.log, "warning") as warning:
            self.build()
        warning.assert_not_called()
        self.clock.advance(86400)
        with self.assertLogs("garmin_ext.setup", "WARNING") as logs:
            _, page = self.build()
        self.assertIn("the Personal API key expires on", logs.output[0])
        self.assertIn(
            '<p class="warn">You said this key expires on',
            setup_page._key_section(page, {"id_hash": auth_store.hash_secret(cookie)}),
        )


class KeyFromTheEnvironment(PageCase):
    mode = "key"
    key_from_env = True

    def test_the_form_is_read_only(self):
        cookie = self.sign_in()
        page = self.get("/setup", cookie).text
        self.assertIn("The key comes from the server&#x27;s variables", page)
        self.assertNotIn('name="garmin_key"', page)
        response = self.post("/setup/key", self.form(cookie, garmin_key=self.key), cookie)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.probed, [])
        self.assertFalse(setup_keys.has_stored_key(os.path.join(self.tmp, "setup")))


class Connector(PageCase):
    def test_the_url_is_public_urls_whatever_the_request_says(self):
        cookie = self.sign_in()
        response = self.get(
            "/setup/connector",
            cookie,
            headers={"Host": "evil.example.com", "X-Forwarded-Host": "evil.example.com", "X-Forwarded-Proto": "http"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn('<input id="url" value="https://coach.example.com/mcp" readonly', response.text)
        self.assertNotIn("evil.example.com", response.text)
        self.assertIn("check that the address bar shows <b>coach.example.com</b>", response.text)

    def test_the_only_script_is_the_copy_button_allowed_by_its_hash(self):
        cookie = self.sign_in()
        response = self.get("/setup/connector", cookie)
        (script,) = re.findall(r"<script\b[^>]*>(.*?)</script[^>]*>", response.text, re.S | re.I)
        digest = base64.b64encode(hashlib.sha256(script.encode("utf-8")).digest()).decode("ascii")
        self.assertEqual(response.headers["content-security-policy"], SETUP_CSP + f"; script-src 'sha256-{digest}'")
        self.assertNotIn("unsafe-inline' 'sha", response.headers["content-security-policy"])
        self.assertNotRegex(response.text, r"\son[a-z]+=")  # no inline handlers
        self.assertNotRegex(self.get("/setup", cookie).text, r"(?i)<script")
        self.assertNotIn("script-src", self.get("/setup", cookie).headers["content-security-policy"])

    def test_the_claude_link_carries_the_url_percent_encoded(self):
        self.assertEqual(
            setup_page.connector_link("https://coach.example.com/mcp"),
            "https://claude.ai/customize/connectors?modal=add-custom-connector&connectorName="
            "Coach%20MCP%20for%20Garmin&connectorUrl=https%3A%2F%2Fcoach.example.com%2Fmcp",
        )
        self.assertEqual(setup_page.CONNECTOR_NAME, setup_page.PRODUCT_NAME)
        cookie = self.sign_in()
        text = self.get("/setup/connector", cookie).text
        self.assertIn("connectorUrl=" + quote(PUBLIC + "/mcp", safe=""), text)
        self.assertIn('target="_blank" rel="noopener noreferrer"', text)


@unittest.skipUnless(HAVE_MCP2, "needs mcp 2.x")
class Selfcheck(unittest.TestCase):
    def test_passes_and_names_a_missing_route(self):
        self.assertIsNone(setup_page.selfcheck())
        with mock.patch.object(setup_page, "ROUTES", setup_page.ROUTES[:-1]):
            with self.assertRaisesRegex(RuntimeError, "^setup_page selfcheck: the routes and auth_config"):
                setup_page.selfcheck()
        with mock.patch.object(setup_keys.SetupKeys, "unseal", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "^setup_page selfcheck: a sealed key does not open$"):
                setup_page.selfcheck()

    def test_the_image_build_runs_it(self):
        with open(os.path.join(EXT, os.pardir, "Dockerfile"), encoding="utf-8") as handle:
            self.assertIn("setup_page.selfcheck();", handle.read())


@unittest.skipUnless(HAVE_MCP2, "needs mcp 2.x")
class FetchSiteOk(unittest.TestCase):
    def check(self, site, origin, **kwargs):
        options = {"allow_none": False, "origin_fallback": True, **kwargs}
        return secure_form.fetch_site_ok(site, origin, PUBLIC, **options)

    def test_setup_rules(self):
        self.assertTrue(self.check("same-origin", None))
        self.assertTrue(self.check(" Same-Origin ", "https://evil.example.com"))  # the browser's own verdict
        for site in ("same-site", "cross-site", "none", "", "bogus"):
            self.assertFalse(self.check(site, PUBLIC), site)
        self.assertTrue(self.check(None, PUBLIC))
        self.assertTrue(self.check(None, PUBLIC + "/"))
        self.assertTrue(self.check(None, "HTTPS://COACH.EXAMPLE.COM:443"))
        for origin in (
            None,
            "",
            "null",
            "https://evil.example.com",
            "http://coach.example.com",
            "https://coach.example.com:8443",
            "https://coach.example.com.evil.example",
            "https://user@coach.example.com",
            "https://coach.example.com/path",
            "coach.example.com",
        ):
            self.assertFalse(self.check(None, origin), origin)

    def test_consent_rules_are_unchanged(self):
        consent = {"allow_none": True, "origin_fallback": False}
        for site in ("same-origin", "none", "NONE"):
            self.assertTrue(self.check(site, None, **consent))
        for site in ("same-site", "cross-site", ""):
            self.assertFalse(self.check(site, None, **consent))
        self.assertTrue(self.check(None, None, **consent))
        self.assertTrue(self.check(None, "https://evil.example.com", **consent))


@unittest.skipUnless(HAVE_MCP2, "needs mcp 2.x")
class Restart(unittest.TestCase):
    def restarter(self, **kwargs):
        calls = []
        return setup_page.Restarter(terminate=lambda: calls.append("term"), **kwargs), calls

    def test_a_relogin_under_the_supervisor_restarts_the_server_once(self):
        restarter, calls = self.restarter(supervised=True, tokens_at_start=True)
        restarter.after_login()
        self.assertEqual((restarter.how, calls), ("self", ["term"]))

    def test_a_first_login_is_left_to_entrypoints_watcher(self):
        restarter, calls = self.restarter(supervised=True, tokens_at_start=False)
        self.assertFalse(restarter.pending)
        restarter.after_login()
        self.assertEqual((restarter.how, calls, restarter.pending), ("watcher", [], True))

    def test_without_a_supervisor_nothing_is_stopped(self):
        for tokens in (True, False):
            restarter, calls = self.restarter(supervised=False, tokens_at_start=tokens)
            restarter.after_login()
            restarter.after_key()
            self.assertEqual((restarter.how, calls, restarter.pending), ("manual", [], False))

    def test_a_stored_key_restarts_under_the_supervisor(self):
        restarter, calls = self.restarter(supervised=True, tokens_at_start=False)
        restarter.after_key()
        self.assertEqual((restarter.how, calls), ("self", ["term"]))

    def test_supervised_means_the_pid_file_names_this_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(setup_page.supervised({"TMPDIR": tmp}))
            for text, expected in ((str(os.getpid()) + "\n", True), ("1", False), ("junk", False)):
                with open(os.path.join(tmp, "garmin-mcp.pid"), "w", encoding="ascii") as handle:
                    handle.write(text)
                self.assertIs(setup_page.supervised({"TMPDIR": tmp}), expected)

    def test_the_default_stop_is_sigterm_to_this_process_after_the_answer(self):
        with mock.patch.object(setup_page.threading, "Timer") as timer:
            setup_page._terminate_soon()
        timer.assert_called_once_with(1.5, os.kill, (os.getpid(), setup_page.signal.SIGTERM))
        timer.return_value.start.assert_called_once_with()


@unittest.skipUnless(HAVE_MCP2, "needs mcp 2.x")
class WrongSecretLog(unittest.TestCase):
    def test_lines_are_capped_and_summed_up_hourly(self):
        clock = FakeClock()
        wrong = setup_page.WrongSecrets(clock)
        with self.assertLogs("garmin_ext.setup", "WARNING") as logs:
            for n in range(30):
                wrong.add(f"203.0.113.{n % 4}", "wrong owner secret")
        self.assertEqual(len(logs.output), setup_page.WRONG_LOG_MAX)
        self.assertEqual(wrong.counts(), (30, 4))
        with mock.patch.object(setup_page.log, "warning") as warning:
            wrong.summarize()
        warning.assert_not_called()  # not an hour yet
        clock.advance(3599)
        with self.assertLogs("garmin_ext.setup", "WARNING") as logs:
            clock.advance(1)
            wrong.add("203.0.113.9", "wrong owner secret")
            wrong.summarize()
        self.assertEqual(
            logs.output[-1], "WARNING:garmin_ext.setup:setup: 1 wrong owner secrets in the last hour from 1 addresses"
        )
        self.assertEqual(wrong.counts(), (1, 1))


if __name__ == "__main__":
    unittest.main()
