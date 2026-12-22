"""Tests for launch.py: the built-in sign-in: main() and --check-config with a network transport (SignInMain
runs main() with a stand-in for owner_auth and with the real one).

    cd ext && python -m unittest discover -s tests -t tests -p test_launch_signin.py

Shared helpers: test_launch_support.py.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import logging
import os
import secrets
import stat
import sys
import types
import unittest
from unittest import mock

import auth_config
import auth_http
import auth_store
import mcp2_compat
import server_instructions
import version
import tool_errors

from test_launch_support import (
    A2,
    A3,
    A5,
    A8,
    fake_secret,
    FULL,
    HAVE_UPSTREAM,
    KEY_VARS,
    load_launch,
    sign_in_env,
    Stubs,
    temp_dir,
    UPSTREAM_MODULES,
    UpstreamCase,
)

# launch.py's serverInfo title and websiteUrl.
TITLE = "Coach MCP for Garmin"
WEBSITE = "https://github.com/ivgenich/coach-mcp-for-garmin"

A12 = "GARMIN_MCP_TRANSPORT=sse cannot be used with the built-in sign-in: use streamable-http"
FRESH_START = "; deleting the file signs everyone out and starts fresh"
# Every path the sign-in serves.
SIGN_IN_PATHS = (
    "/authorize",
    "/token",
    "/register",
    "/revoke",
    "/.well-known/oauth-authorization-server",
    "/.well-known/oauth-protected-resource/mcp",
    "/mcp",
    "/consent",
    "/.well-known/oauth-protected-resource",
)
# Sign-in settings a test may set; any other value the test runner happens to
# have is cleared, so it cannot leak into a test.
SIGN_IN_VARS = (
    "GARMIN_MCP_TRANSPORT",
    "PUBLIC_URL",
    "RAILWAY_PUBLIC_DOMAIN",
    "RAILWAY_PROJECT_ID",
    "RAILWAY_ENVIRONMENT_ID",
    "RAILWAY_SERVICE_ID",
    "RAILWAY_DEPLOYMENT_ID",
    "OWNER_SECRET",
    "MCP_BEARER_TOKEN",
    "AUTH_DB",
    "ALLOWED_REDIRECT_URIS",
)


# --- The sign-in in main() ---------------------------------------------------
class Tagged:
    """ASGI middleware with one option, standing in for owner_auth's."""

    def __init__(self, app, tag):
        self.app, self.tag = app, tag

    async def __call__(self, scope, receive, send):
        await self.app(scope, receive, send)


class FakeOwnerAuth:
    """Stands in for owner_auth in sys.modules and records what launch.py
    calls. Its settings are real AuthSettings and its provider a bare
    object: MCPServer only stores the provider when it is built."""

    def __init__(self):
        from mcp.server.auth.settings import AuthSettings

        self.calls = []
        self.settings = AuthSettings(
            issuer_url="https://coach.example.com",
            resource_server_url="https://coach.example.com/mcp",
            validate_token_resource=True,
        )
        self.provider = object()
        self.module = types.ModuleType("owner_auth")
        self.module.build = self.build
        self.module.asgi_middleware = self.asgi_middleware
        self.module.register_routes = self.register_routes

    def build(self, config):
        self.calls.append("build")
        self.config = config
        self.auth = types.SimpleNamespace(config=config, settings=self.settings, provider=self.provider)
        return self.auth

    def asgi_middleware(self, auth):
        self.calls.append("asgi_middleware")
        self.middleware_auth = auth
        return [(Tagged, {"tag": "registration filter"})]

    def register_routes(self, app, auth):
        self.calls.append("register_routes")
        self.routes_app, self.routes_auth = app, auth


class LogLines(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


@contextlib.contextmanager
def captured_logs(name="garmin_ext"):
    """The messages logged under `name` at INFO or above, kept away from the
    root logger's handlers."""
    logger = logging.getLogger(name)
    handler, saved = LogLines(), (logger.level, logger.propagate)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.addHandler(handler)
    try:
        yield handler.lines
    finally:
        logger.removeHandler(handler)
        logger.setLevel(saved[0])
        logger.propagate = saved[1]


def asgi_request(app, method, path, client_ip, extra_headers=(), body=b""):
    """One request to an ASGI app in process, as Caddy (a loopback peer)
    forwards it for `client_ip`: (status, headers). `extra_headers` are
    (name, value) text pairs added after Caddy's."""

    async def go():
        sent = []
        chunks = [{"type": "http.request", "body": body, "more_body": False}]

        async def receive():
            if chunks:
                return chunks.pop()
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)

        headers = [(b"host", b"127.0.0.1:8000"), (b"x-client-ip", client_ip.encode())]
        headers += [(name.lower().encode("latin-1"), value.encode("latin-1")) for name, value in extra_headers]
        if body:
            headers.append((b"content-length", str(len(body)).encode()))
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "root_path": "",
            "query_string": b"",
            "headers": headers,
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 8000),
        }
        await app(scope, receive, send)
        return sent

    start = next(m for m in asyncio.run(go()) if m["type"] == "http.response.start")
    return start["status"], dict(start["headers"])


def uvicorn_stack(app, environ):
    """The ASGI app uvicorn serves for `app`, built as the SDK builds it
    (uvicorn.Config with its defaults, so proxy headers on) under `environ`,
    the environment main() handed to the server. Nothing is bound; log_config
    is None only to leave the test run's loggers alone."""
    import uvicorn

    with mock.patch.dict(os.environ):
        os.environ.pop("FORWARDED_ALLOW_IPS", None)
        if "FORWARDED_ALLOW_IPS" in environ:
            os.environ["FORWARDED_ALLOW_IPS"] = environ["FORWARDED_ALLOW_IPS"]
        config = uvicorn.Config(app, host="127.0.0.1", port=8331, log_level="info", log_config=None)
        config.load()
    return config.loaded_app


@unittest.skipUnless(HAVE_UPSTREAM, "needs upstream garmin_mcp on mcp 2.x")
class SignInMain(UpstreamCase):
    """launch.main() with a network transport, through upstream's main() up
    to app.run(), with the Garmin login and the server loop stubbed out."""

    def setUp(self):
        super().setUp()
        self.launch = load_launch(self, Stubs().modules)
        self.db = os.path.join(temp_dir(self), "auth.sqlite")
        # main() puts the query-string filter on uvicorn's access logger.
        access = logging.getLogger("uvicorn.access")
        self.addCleanup(setattr, access, "filters", list(access.filters))
        saved = sys.modules.get("owner_auth")
        self.addCleanup(self.restore_owner_auth, saved)
        self.addCleanup(self.forget_auth)

    @staticmethod
    def restore_owner_auth(saved):
        if saved is None:
            sys.modules.pop("owner_auth", None)
        else:
            sys.modules["owner_auth"] = saved

    def forget_auth(self):
        auth, self.launch._AUTH = self.launch._AUTH, None
        self.launch._SETUP = None
        store = getattr(getattr(auth, "provider", None), "store", None)
        if store is not None:  # the real owner_auth keeps its database open
            store.close()

    def serve(self, env, owner_auth=None):
        """(served server or None, stderr, exit code or None, log lines)."""
        import garmin_mcp
        from mcp.server.mcpserver import MCPServer

        if owner_auth is not None:
            sys.modules["owner_auth"] = owner_auth
            # A fake sign-in has no database for the setup page: these tests run without the page, as with
            # SETUP_PAGE=off (the real one is built in test_main_with_the_real_owner_auth).
            env = {"SETUP_PAGE": "off", **env}
        self.addCleanup(setattr, sys, "stdout", sys.stdout)  # upstream's main() wraps it
        for name in UPSTREAM_MODULES:  # and configures each module's client
            mod = getattr(garmin_mcp, name)
            self.addCleanup(setattr, mod, "garmin_client", getattr(mod, "garmin_client", None))
        served = []
        self.run_environ = None

        def run(server, *args, **kwargs):
            served.append(server)
            self.run_environ = dict(os.environ)  # what uvicorn.Config would read

        # SKILLS off: skills are on by default from 1.4.2, and these tests compare the sign-in settings without them.
        base = {
            "GARMIN_MCP_STATELESS_HTTP": "true",
            "GARMIN_MCP_HOST": "127.0.0.1",
            "GARMIN_MCP_PORT": "8331",
            "SKILLS": "off",
            **FULL,
        }
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, {**base, **env}))
            for key in (
                ("GARMIN_ENABLED_TOOLS", "GARMIN_DISABLED_TOOLS", "FORWARDED_ALLOW_IPS") + SIGN_IN_VARS + KEY_VARS[1:]
            ):
                if key not in env:
                    os.environ.pop(key, None)
            stack.enter_context(mock.patch.object(garmin_mcp._PendingGarminClient, "start", lambda self, login: None))
            stack.enter_context(mock.patch.object(MCPServer, "run", run))
            err = stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            logs = stack.enter_context(captured_logs())
            try:
                self.launch.main([])
            except SystemExit as exc:
                self.assertEqual(served, [])
                return None, err.getvalue(), exc.code, logs
        (server,) = served
        return server, err.getvalue(), None, logs

    def test_main_registers_the_sign_in_secrets_for_redaction(self):
        bearer = fake_secret()
        env = sign_in_env(self.db, MCP_BEARER_TOKEN=bearer)
        _server, err, code, _logs = self.serve(env, FakeOwnerAuth().module)
        self.assertIsNone(code, err)
        for value in (env["OWNER_SECRET"], bearer):
            self.assertIn(value, tool_errors.registered_secrets())
            self.assertNotIn(value, tool_errors.redact(f"a line with {value} in it"))

    def test_main_hands_the_sign_in_to_the_server(self):
        fake = FakeOwnerAuth()
        bearer = fake_secret()
        env = sign_in_env(self.db, MCP_BEARER_TOKEN=bearer)
        server, err, code, logs = self.serve(env, fake.module)
        self.assertIsNone(code, err)
        self.assertEqual(fake.calls, ["build", "asgi_middleware", "register_routes"])
        config = fake.config
        self.assertEqual(
            (config.public_url, config.db_path, config.static_bearer), ("https://coach.example.com", self.db, bearer)
        )
        self.assertIs(self.launch._AUTH, fake.auth)
        self.assertIs(fake.middleware_auth, fake.auth)
        # The overrides carry the instructions and the sign-in's settings and provider into the server.
        self.assertEqual(
            mcp2_compat._server_overrides,
            {
                "name": "coach-mcp-for-garmin",
                "title": TITLE,
                "website_url": WEBSITE,
                "version": version.VERSION,
                "instructions": server_instructions.INSTRUCTIONS,
                "auth": fake.settings,
                "auth_server_provider": fake.provider,
            },
        )
        self.assertEqual(server.instructions, server_instructions.INSTRUCTIONS)
        self.assertEqual(server.settings.auth, fake.settings)
        self.assertIs(server._auth_server_provider, fake.provider)
        # The rate limit first (outermost), the refused-bearer log, then owner_auth's middleware.
        self.assertEqual(
            mcp2_compat._asgi_middleware,
            [
                (auth_http.SignInRateLimit, {"hsts_paths": ("/consent",)}),
                (auth_http.BearerRefusalLog, {}),
                (Tagged, {"tag": "registration filter"}),
            ],
        )
        # The courses hook adds the sign-in's routes to the app upstream's main() built.
        self.assertIs(fake.routes_auth, fake.auth)
        self.assertIs(fake.routes_app._app, server)
        self.assertTrue(
            any(isinstance(f, auth_http.DropQueryString) for f in logging.getLogger("uvicorn.access").filters)
        )
        self.assertIn("sign-in: on, issuer https://coach.example.com, static bearer on", logs)
        for value in (bearer, env["OWNER_SECRET"]):
            self.assertNotIn(value, err + "\n".join(logs))

    def test_bad_sign_in_settings_exit_1_before_anything_is_built(self):
        fake = FakeOwnerAuth()
        env = sign_in_env(self.db, PUBLIC_URL="http://example.com/mcp")
        server, err, code, _ = self.serve(env, fake.module)
        self.assertEqual((server, code), (None, 1))
        lines = [line for line in err.splitlines() if line.startswith("launch:")]
        self.assertEqual(lines, ["launch: config error: " + A2, "launch: config error: " + A3])
        self.assertEqual(fake.calls, [])
        self.assertIsNone(self.launch._AUTH)
        self.assertFalse(os.path.exists(self.db))
        self.assertNotIn(env["OWNER_SECRET"], err)

    def test_stdio_has_no_sign_in_and_clears_left_over_middleware(self):
        fake = FakeOwnerAuth()
        mcp2_compat.set_asgi_middleware((Tagged, {"tag": "left over"}))
        server, err, code, _ = self.serve(
            {"GARMIN_MCP_TRANSPORT": "stdio", "PUBLIC_URL": "http://example.com/mcp", **FULL}, fake.module
        )
        self.assertIsNone(code, err)
        self.assertEqual(fake.calls, [])
        self.assertIsNone(self.launch._AUTH)
        self.assertIsNone(server.settings.auth)
        self.assertEqual(
            mcp2_compat._server_overrides,
            {
                "name": "coach-mcp-for-garmin",
                "title": TITLE,
                "website_url": WEBSITE,
                "version": version.VERSION,
                "instructions": server_instructions.INSTRUCTIONS,
            },
        )
        self.assertEqual(mcp2_compat._asgi_middleware, [])

    def test_a_guessable_owner_secret_stops_the_start(self):
        # Security review S6: a warning in 1.4.1, refused from 1.4.2 with one fixed line that never holds it.
        weak = "passwordpassword1234567890abcdef"
        with mock.patch.object(auth_store, "SECRET_FP_ITERATIONS", 1000):
            server, err, code, logs = self.serve(sign_in_env(self.db, OWNER_SECRET=weak, SETUP_PAGE="off"))
        self.assertEqual(code, 1)
        self.assertIn("launch: config error: " + auth_config.ERR_A17, err)
        self.assertNotIn(weak, "\n".join(logs) + err)

    def test_main_with_the_real_owner_auth(self):
        import owner_auth
        from mcp.server.auth.middleware.auth_context import AuthContextMiddleware
        from starlette.middleware.authentication import AuthenticationMiddleware

        env = sign_in_env(self.db)
        with mock.patch.object(auth_store, "SECRET_FP_ITERATIONS", 1000):
            server, err, code, logs = self.serve(env)
        self.assertIsNone(code, err)
        self.assertIsInstance(self.launch._AUTH, owner_auth.OwnerAuth)
        self.assertEqual(stat.S_IMODE(os.stat(self.db).st_mode), 0o600)
        app = server.streamable_http_app()
        self.assertLessEqual(set(SIGN_IN_PATHS), {getattr(route, "path", None) for route in app.routes})
        # The browser setup page is served beside the sign-in, and a 429 on its paths carries HSTS too.
        self.assertLessEqual(set(auth_config.SETUP_PATHS), {getattr(route, "path", None) for route in app.routes})
        self.assertEqual(app.user_middleware[0].kwargs, {"hsts_paths": ("/consent",) + auth_config.SETUP_PATHS})
        self.assertEqual(self.launch._SETUP.mode, "full")
        self.assertIn("setup page: on at https://coach.example.com/setup", logs)
        # The adapter's hook: the rate limit outermost, then owner_auth's
        # registration filter, Origin check, iss parameter and consent cookie, all
        # outside the SDK's own authentication.
        self.assertEqual(
            [m.cls for m in app.user_middleware],
            [
                auth_http.SignInRateLimit,
                auth_http.BearerRefusalLog,
                owner_auth.RegistrationFilter,
                owner_auth.OriginCheck,
                owner_auth.IssuerParameter,
                owner_auth.ConsentBrowserCookie,
                AuthenticationMiddleware,
                AuthContextMiddleware,
            ],
        )
        self.assertEqual(app.user_middleware[2].kwargs, owner_auth.asgi_middleware(self.launch._AUTH)[0][1])
        # Upstream's async tools take the tool loop on this path too.
        tool = server._tool_manager.get_tool("get_activities")
        self.assertIs(getattr(tool.fn, mcp2_compat.TOOL_LOOP_MARKER, None), True)
        # The served app limits /authorize to 30 requests per 10 minutes per IP.
        with captured_logs() as lines, contextlib.redirect_stderr(io.StringIO()):
            answers = [asgi_request(app, "GET", "/authorize", "203.0.113.9") for _ in range(31)]
            other_caller = asgi_request(app, "GET", "/authorize", "203.0.113.10")
        self.assertEqual({status for status, _ in answers[:30]}, {400})  # no client_id
        status, headers = answers[30]
        self.assertEqual(status, 429)
        self.assertIn(b"retry-after", headers)
        self.assertEqual(other_caller[0], 400)
        limited = [line for line in lines if line.startswith("rate limit:")]
        self.assertEqual(len(limited), 1, limited)
        self.assertRegex(limited[0], r"^rate limit: GET /authorize \(per-ip\) from 203\.0\.113\.9, retry in \d+s$")
        self.assertIn("sign-in: on, issuer https://coach.example.com, static bearer off", logs)
        self.assertNotIn(env["OWNER_SECRET"], err + "\n".join(logs))

    def test_setup_page_off_serves_no_setup_route(self):
        env = sign_in_env(self.db, SETUP_PAGE="off")
        with mock.patch.object(auth_store, "SECRET_FP_ITERATIONS", 1000):
            server, err, code, logs = self.serve(env)
        self.assertIsNone(code, err)
        self.assertIsNone(self.launch._SETUP)
        app = server.streamable_http_app()
        paths = {getattr(route, "path", None) for route in app.routes}
        self.assertLessEqual(set(SIGN_IN_PATHS), paths)
        self.assertEqual({path for path in paths if path and path.startswith("/setup")}, set())
        for path in auth_config.SETUP_PATHS:  # every one answers 404 (through the rate limit)
            for method in ("GET", "POST"):
                self.assertEqual(asgi_request(app, method, path, "203.0.113.9")[0], 404, (method, path))
        self.assertEqual(app.user_middleware[0].kwargs, {"hsts_paths": ("/consent",)})
        self.assertIn("setup page: off (SETUP_PAGE=off)", logs)
        # Anything but on or off stops the start.
        server, err, code, _ = self.serve(sign_in_env(self.db, SETUP_PAGE="maybe"))
        self.assertEqual((server, code), (None, 1))
        self.assertIn("launch: config error: SETUP_PAGE must be on or off (unset means on)", err)

    def test_readyz_names_a_login_that_expired_after_the_start(self):
        import garmin_mcp

        self.addCleanup(setattr, garmin_mcp, "_readiness", garmin_mcp._readiness)
        with mock.patch.object(auth_store, "SECRET_FP_ITERATIONS", 1000):
            server, err, code, _ = self.serve(sign_in_env(self.db, SETUP_PAGE="off"))
        self.assertIsNone(code, err)
        app = server.streamable_http_app()

        def readyz():
            body = []

            async def tap(scope, receive, send):  # asgi_request() gives no body
                async def keep(message):
                    body.append(message.get("body", b""))
                    await send(message)

                await app(scope, receive, keep)

            return asgi_request(tap, "GET", "/readyz", "203.0.113.9")[0], json.loads(b"".join(body))

        with mock.patch.object(garmin_mcp._PendingGarminClient, "login_state", lambda self: "ready"):
            self.assertEqual(readyz(), (200, {"status": "ready"}))
            self.launch._GUARD.after_outcome("worker", "login")
            self.assertEqual(readyz(), (200, {"status": "ready", "garmin_login": "expired"}))
            self.launch._GUARD.after_outcome("tool", None)
            self.assertEqual(readyz(), (200, {"status": "ready"}))

    def test_key_mode_starts_without_a_key_then_loads_the_one_the_page_stored(self):
        import garmin_mcp
        import key_mode
        import setup_keys

        self.addCleanup(setattr, garmin_mcp, "init_api", garmin_mcp.init_api)
        self.addCleanup(setup_keys._MASTERS.clear)
        cache = os.path.join(temp_dir(self), "garmin-key", "token.json")
        env = sign_in_env(self.db, GARMIN_AUTH="key", GARMIN_KEY_TOKEN_CACHE=cache)
        with (
            mock.patch.object(auth_store, "SECRET_FP_ITERATIONS", 1000),
            mock.patch.object(key_mode, "install") as install,
        ):
            server, err, code, logs = self.serve(env)
            self.assertIsNone(code, err)
            install.assert_not_called()
            # Upstream's login gives no client: /readyz says failed until the owner enters a key.
            self.assertIsNone(garmin_mcp.init_api("ignored@example.invalid", "ignored"))
            page = self.launch._SETUP
            self.assertEqual((page.mode, page.key_from_env, page.key_cache), ("key", False, cache))
            self.assertIs(page.probe_key, key_mode.probe_key)
            self.assertTrue(any("no Personal API key yet" in line for line in logs))
            # The page stores a key (sealed beside the sign-in database); the next start installs it.
            key = "gk_" + fake_secret()
            setup_keys.store_key(page.keys, page.key_folder, key, 90)
            self.assertEqual(page.key_folder, os.path.join(os.path.dirname(self.db), "setup"))
            self.forget_auth()
            server, err, code, logs = self.serve(env)
            self.assertIsNone(code, err)
            install.assert_called_once_with(key, cache)
            self.assertIn(key, tool_errors.registered_secrets())
            self.assertFalse(self.launch._SETUP.key_from_env)
            self.assertNotIn(key, err + "\n".join(logs))
            # A key in the variable wins, and the page's form is then read-only.
            self.forget_auth()
            env_key = "gk_" + fake_secret()
            server, err, code, _ = self.serve(dict(env, GARMIN_PERSONAL_API_KEY=env_key))
            self.assertIsNone(code, err)
            self.assertEqual(install.call_args.args, (env_key, cache))
            self.assertTrue(self.launch._SETUP.key_from_env)
            # A changed owner secret: the stored key no longer opens, is deleted, and the server starts without.
            self.forget_auth()
            install.reset_mock()
            setup_keys._MASTERS.clear()
            server, err, code, logs = self.serve(dict(env, OWNER_SECRET=fake_secret()))
            self.assertIsNone(code, err)
            install.assert_not_called()
            self.assertEqual(os.listdir(page.key_folder), [])
            self.assertTrue(any("can no longer be opened" in line for line in logs))
            self.assertNotIn(key, err + "\n".join(logs))

    def real_app(self):
        """main() with the real owner_auth: the app the SDK would serve."""
        with mock.patch.object(auth_store, "SECRET_FP_ITERATIONS", 1000):
            server, err, code, _ = self.serve(sign_in_env(self.db))
        self.assertIsNone(code, err)
        return server.streamable_http_app()

    def test_callers_behind_an_edge_hop_keep_their_own_buckets(self):
        # V1-1: Caddy's X-Forwarded-For ends with the edge's address. uvicorn,
        # as the SDK starts it, must not put that in place of the peer (Caddy),
        # or client_ip() ignores X-Client-IP and every caller shares a bucket.
        served = uvicorn_stack(self.real_app(), self.run_environ)
        hop = [("X-Forwarded-For", "100.64.0.7")]
        with captured_logs() as lines, contextlib.redirect_stderr(io.StringIO()):
            callers = [asgi_request(served, "POST", "/consent", "203.0.113.%d" % n, hop)[0] for n in range(1, 22)]
            one = [asgi_request(served, "POST", "/consent", "203.0.113.99", hop)[0] for _ in range(21)]
        self.assertEqual(set(callers), {400})  # 21 callers, none limited
        self.assertEqual((set(one[:20]), one[20]), ({400}, 429))  # one caller still is
        # N-8: with an https PUBLIC_URL the consent page's 429 carries its HSTS as its other answers do
        status, headers = asgi_request(served, "POST", "/consent", "203.0.113.99", hop)
        self.assertEqual((status, headers.get(b"strict-transport-security")), (429, b"max-age=31536000"))
        import owner_auth

        self.assertEqual(auth_http.HSTS_VALUE, owner_auth.HSTS_VALUE)
        limited = [line for line in lines if line.startswith("rate limit:")]
        self.assertEqual(limited, [line for line in limited if " from 203.0.113.99, " in line])
        self.assertEqual(len(limited), 1, limited)
        self.assertEqual(self.run_environ.get("FORWARDED_ALLOW_IPS"), "")

    def test_a_trailing_slash_never_redirects_to_the_internal_address(self):
        # Behind Caddy the Host is the loopback upstream: Starlette's slash redirect sent /consent/?req=...
        # and POST /token/ (307: method and body kept) to http://127.0.0.1:8000, off HTTPS.
        app = self.real_app()
        with captured_logs(), contextlib.redirect_stderr(io.StringIO()):
            answers = {
                (method, path): asgi_request(app, method, path, "203.0.113.40")
                for method, path in (
                    ("GET", "/consent/"),
                    ("GET", "/authorize/"),
                    ("POST", "/token/"),
                    ("POST", "/register/"),
                    ("POST", "/revoke/"),
                    ("GET", "/.well-known/oauth-authorization-server/"),
                )
            }
            exact = asgi_request(app, "GET", "/.well-known/oauth-authorization-server", "203.0.113.40")
        for where, (status, headers) in answers.items():
            with self.subTest(where=where):
                self.assertEqual(status, 404)
                self.assertNotIn(b"location", headers)
        self.assertEqual(exact[0], 200)

    def test_a_refused_bearer_token_on_mcp_is_logged_once_per_caller(self):
        # The SDK's own 401 writes no line: a run of guesses at the static token must show in the log.
        app = self.real_app()
        guess = "guess-" + secrets.token_hex(16)
        mcp = [
            ("Authorization", "Bearer " + guess),
            ("Content-Type", "application/json"),
            ("Accept", "application/json, text/event-stream"),
        ]
        body = b'{"jsonrpc":"2.0","id":1,"method":"ping"}'
        with captured_logs() as lines, contextlib.redirect_stderr(io.StringIO()):
            statuses = [asgi_request(app, "POST", "/mcp", "203.0.113.30", mcp, body)[0] for _ in range(30)]
            statuses.append(asgi_request(app, "POST", "/mcp", "203.0.113.31", mcp, body)[0])
        self.assertEqual(set(statuses), {401})
        refused = [line for line in lines if line.startswith("mcp: refused a bearer token")]
        self.assertEqual(
            refused,
            [
                "mcp: refused a bearer token from 203.0.113.30 (unknown, expired or revoked; logged once per address and hour)",
                "mcp: refused a bearer token from 203.0.113.31 (unknown, expired or revoked; logged once per address and hour)",
            ],
        )
        self.assertNotIn(guess, "\n".join(lines))

    def test_methods_no_client_needs_get_405_before_the_sdk(self):
        # V1-2: HEAD /authorize reads the form as POST does, and an OPTIONS that
        # is not a CORS preflight reaches the /register handler.
        app = self.real_app()
        form = (
            "response_type=code&client_id=x&code_challenge_method=S256&code_challenge="
            + "c" * 43
            + "&redirect_uri=https%3A%2F%2Fclaude.ai%2Fapi%2Fmcp%2Fauth_callback"
        ).encode()
        registration = json.dumps(
            {
                "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"],
                "client_name": "Claude",
                "token_endpoint_auth_method": "client_secret_post",
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
            }
        ).encode()
        with captured_logs(), contextlib.redirect_stderr(io.StringIO()):
            head = asgi_request(
                app, "HEAD", "/authorize", "203.0.113.20", [("Content-Type", "application/x-www-form-urlencoded")], form
            )
            options = asgi_request(
                app, "OPTIONS", "/register", "203.0.113.20", [("Content-Type", "application/json")], registration
            )
            preflight = asgi_request(
                app,
                "OPTIONS",
                "/register",
                "203.0.113.20",
                [("Origin", "https://app.example.com"), ("Access-Control-Request-Method", "POST")],
            )
            registered = asgi_request(
                app, "POST", "/register", "203.0.113.20", [("Content-Type", "application/json")], registration
            )
        self.assertEqual((head[0], head[1].get(b"allow")), (405, b"GET, POST"))
        self.assertEqual((options[0], options[1].get(b"allow")), (405, b"POST"))
        self.assertEqual(preflight[0], 200)  # the SDK's CORS layer answers it
        self.assertEqual(registered[0], 201)  # the same body by POST registers
        self.assertEqual(self.launch._AUTH.provider.store.counts()[0], 1)


class SignInCheckConfig(unittest.TestCase):
    """check_config() with the sign-in: on for any transport but stdio, its
    errors after the tool and REPORT_TZ ones, and AUTH_DB opened only when
    the settings are valid. Standard library only (the tool policy is
    stubbed; auth_config and auth_store are stdlib modules)."""

    def setUp(self):
        self.launch = load_launch(self, Stubs().modules)
        patcher = mock.patch.object(self.launch, "allowed_tools", return_value=frozenset({"get_stats"}))
        self.allowed_tools = patcher.start()
        self.addCleanup(patcher.stop)
        self.db = os.path.join(temp_dir(self), "auth.sqlite")

    def check(self, env, writable=()):
        """(check_config(env), the check_writable mock, which returns `writable`)."""
        env = {key: value for key, value in {**FULL, **env}.items() if value is not None}
        with mock.patch.object(self.launch.auth_store, "check_writable", return_value=list(writable)) as opened:
            return self.launch.check_config(env), opened

    def test_no_sign_in_lines_without_a_network_transport(self):
        bad = {
            "REPORT_TZ": "Europe/London",
            "PUBLIC_URL": "http://example.com/mcp",
            "OWNER_SECRET": fake_secret(6),
            "MCP_BEARER_TOKEN": "not a token",
            "AUTH_DB": "relative/auth.sqlite",
        }
        for transport in (None, "", "stdio", " STDIO "):
            env = dict(bad) if transport is None else dict(bad, GARMIN_MCP_TRANSPORT=transport)
            with self.subTest(transport=transport):
                result, opened = self.check(env)
                self.assertEqual(result, (frozenset({"get_stats"}), []))
                opened.assert_not_called()

    def test_sign_in_errors_come_after_the_tool_and_report_tz_errors_in_order(self):
        self.allowed_tools.side_effect = self.launch.ConfigError(["a tool problem"])
        env = sign_in_env(
            self.db,
            PUBLIC_URL="http://example.com/mcp",
            OWNER_SECRET=fake_secret(6),
            MCP_BEARER_TOKEN="TEST ONLY " + secrets.token_urlsafe(24),
        )  # no REPORT_TZ
        (allowed, errors), opened = self.check(env)
        self.assertEqual(allowed, frozenset())
        self.assertEqual(errors[0], "a tool problem")
        self.assertTrue(errors[1].startswith("REPORT_TZ"), errors)
        self.assertEqual(errors[2:], [A2, A3, A5, A8])
        opened.assert_not_called()

    def test_sse_is_refused_with_the_sign_in(self):
        (allowed, errors), opened = self.check(sign_in_env(self.db, GARMIN_MCP_TRANSPORT="sse", REPORT_TZ="UTC"))
        self.assertEqual(errors, [A12])
        opened.assert_not_called()

    def test_auth_db_is_checked_only_when_the_settings_are_valid(self):
        env = sign_in_env(self.db, REPORT_TZ="UTC")
        result, opened = self.check(env)
        self.assertEqual(result, (frozenset({"get_stats"}), []))
        opened.assert_called_once_with(self.db)
        line = f"AUTH_DB: cannot open {self.db}: OSError: no{FRESH_START}"
        (_, errors), opened = self.check(env, writable=[line])
        self.assertEqual(errors, [line])
        opened.assert_called_once_with(self.db)

    def test_a_guessable_owner_secret_is_an_error_line(self):
        # Security review S6: a warning line in 1.4.1, an error from 1.4.2.
        weak = "passwordpassword1234567890abcdef"
        with contextlib.redirect_stderr(io.StringIO()) as err:
            code = self.launch._check_config_cli(sign_in_env(self.db, REPORT_TZ="UTC", OWNER_SECRET=weak))
        self.assertEqual(code, 1)
        self.assertEqual(err.getvalue().splitlines(), ["launch: config error: " + auth_config.ERR_A17])
        self.assertNotIn(weak, err.getvalue())
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.launch._check_config_cli(sign_in_env(self.db, REPORT_TZ="UTC")), 0)
        self.assertNotIn("warning", err.getvalue())

    def test_the_real_auth_db_check(self):
        # Valid settings: the file is created 0600, as the server would.
        self.assertEqual(
            self.launch.check_config(sign_in_env(self.db, REPORT_TZ="UTC")), (frozenset({"get_stats"}), [])
        )  # sign_in_env sets GARMIN_AUTH=full
        self.assertEqual(stat.S_IMODE(os.stat(self.db).st_mode), 0o600)
        # A path that cannot be a database file: one A13 line.
        blocked = os.path.join(self.db, "auth.sqlite")  # under a regular file
        allowed, errors = self.launch.check_config(sign_in_env(blocked, REPORT_TZ="UTC"))
        self.assertEqual(len(errors), 1, errors)
        self.assertTrue(errors[0].startswith(f"AUTH_DB: cannot open {blocked}: "), errors)
        self.assertTrue(errors[0].endswith(FRESH_START), errors)


if __name__ == "__main__":
    unittest.main()
