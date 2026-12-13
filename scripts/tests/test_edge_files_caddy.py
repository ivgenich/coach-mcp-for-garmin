"""Edge files' checks: the Caddyfile, the caddy binary and a Caddy run, and config/edge.Caddyfile."""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

# The support module sits beside this file: found also when the file is run by path (ci-local.sh --changed).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_edge_files_support import (
    CADDYFILE,
    COMPOSE,
    ROOT,
    code_lines,
    read,
)

REAL_ROUTES = (
    "/mcp",
    "/mcp/",
    "/healthz",
    "/readyz",
    "/authorize",
    "/consent",
    "/register",
    "/token",
    "/revoke",
    "/.well-known/oauth-protected-resource",
    "/.well-known/oauth-protected-resource/mcp",
    "/.well-known/oauth-authorization-server",
    "/setup",
    "/setup/signin",
    "/setup/signout",
    "/setup/signout-all",
    "/setup/garmin",
    "/setup/mfa",
    "/setup/cancel",
    "/setup/key",
    "/setup/done",
    "/setup/connector",
)


def caddy_block(code, opener):
    """The stripped lines inside the first `<opener> {` ... matching `}` block."""
    lines = [line.strip() for line in code]
    start = lines.index(opener + " {")
    depth, body = 1, []
    for line in lines[start + 1 :]:
        depth += line.endswith("{") - (line == "}")
        if depth == 0:
            return body
        body.append(line)
    raise AssertionError("unclosed block: " + opener)


def find_caddy():
    for candidate in (
        os.environ.get("CADDY"),
        shutil.which("caddy"),
        "/opt/homebrew/bin/caddy",
        "/usr/local/bin/caddy",
        "/usr/bin/caddy",
    ):
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


CADDY = find_caddy()


class Caddyfile(unittest.TestCase):
    """Caddy is the edge only: it logs safely, caps bodies, answers 410 for the
    removed URL-token form and passes every token to Python."""

    def setUp(self):
        self.code = code_lines(read(CADDYFILE))
        self.text = "\n".join(self.code)

    def test_holds_no_secret_and_never_strips_authorization(self):
        # Comments may name the variables (to say Caddy never gets them); code may not.
        for needle in ("MCP_BEARER_TOKEN", "OWNER_SECRET", "-Authorization", "@authorized"):
            with self.subTest(needle=needle):
                self.assertNotIn(needle, self.text)

    def test_access_log_drops_what_could_replay_a_sign_in(self):
        log = caddy_block(self.code, "log")
        self.assertIn("output stdout", log)
        # Every request header goes (V1-5): a token sent in a header with any
        # name, not only Authorization, stays out of `railway logs`.
        self.assertEqual(
            caddy_block(self.code, "format filter"),
            [
                'request>uri regexp "\\?.*$" "?REDACTED"',
                "request>headers delete",
                "resp_headers>Location delete",
                "resp_headers>Set-Cookie delete",
            ],
        )

    def test_removed_token_path_answers_410_unlogged_and_unproxied(self):
        self.assertIn("@legacy path_regexp legacy ^/[A-Za-z0-9._~-]{32,}(/|$)", self.text)
        self.assertEqual(caddy_block(self.code, "handle @legacy"), ["log_skip", "respond 410"])

    def test_legacy_pattern_spares_every_real_route(self):
        pattern = re.search(r"@legacy path_regexp legacy (\S+)", self.text).group(1)
        legacy = re.compile(pattern)  # RE2 and Python agree on this pattern
        for path in REAL_ROUTES:
            with self.subTest(path=path):
                self.assertIsNone(legacy.search(path))
        for path in ("/" + "0" * 64 + "/mcp", "/" + "a" * 32, "/" + "A1._~-" * 6 + "/x"):
            with self.subTest(path=path):
                self.assertIsNotNone(legacy.search(path))
        self.assertIsNone(legacy.search("/" + "a" * 31 + "/mcp"))

    def test_sign_in_request_bodies_are_capped(self):
        for path, size in (("/consent", "16KB"), ("/authorize", "16KB"), ("/register", "64KB")):
            with self.subTest(path=path):
                self.assertEqual(caddy_block(self.code, "request_body " + path), ["max_size " + size])

    def test_proxy_target_and_headers(self):
        proxy = caddy_block(self.code, "reverse_proxy 127.0.0.1:{$GARMIN_MCP_PORT:8000}")
        for line in (
            "header_up Host {upstream_hostport}",
            "header_up X-Client-IP {client_ip}",
            "header_up -X-Forwarded-For",
            "header_down -Server",
            "flush_interval -1",
        ):
            with self.subTest(line=line):
                self.assertIn(line, proxy)
        # Origin reaches Python, which checks it on /mcp (owner_auth.OriginCheck).
        self.assertFalse(any("Origin" in line for line in proxy), proxy)
        servers = caddy_block(self.code, "servers")
        # The caller-address header: X-Real-IP on Railway, CF-Connecting-IP behind a
        # Cloudflare Tunnel (compose.yaml sets EDGE_CLIENT_IP_HEADER; launch.py checks it).
        self.assertEqual(
            servers, ["trusted_proxies static 0.0.0.0/0 ::/0", "client_ip_headers {$EDGE_CLIENT_IP_HEADER:X-Real-IP}"]
        )

    def test_error_answers_carry_no_banner(self):
        # The site's `header -Server` does not reach error routes: without these
        # lines a 502 (server restarting) or Caddy's own 413 says "Server: Caddy".
        block = caddy_block(self.code, "handle_errors")
        self.assertEqual(block[:2] + block[-1:], ["header -Server", "header -Via", 'respond "" {err.status_code}'])

    def test_a_setup_page_reload_during_the_restart_gets_a_fixed_line(self):
        # The setup page restarts the server after a login; its "connected" page reloads meanwhile. Only a
        # GET of a setup path, only for a 502, a fixed text, never cached; every other error stays empty.
        block = caddy_block(self.code, "handle_errors")
        self.assertEqual(
            block[2:-1],
            [
                "@setup_restarting {",
                "method GET",
                "path /setup /setup/*",
                "expression `{err.status_code} == 502`",
                "}",
                "handle @setup_restarting {",
                "header Cache-Control no-store",
                "header Refresh 5",
                'respond "The server is restarting. This page reloads in a few seconds." 502',
                "}",
            ],
        )


@unittest.skipUnless(CADDY, "no caddy binary found")
class CaddyBinary(unittest.TestCase):
    """The Caddyfile parses, and the adapted JSON proxies the way the sign-in needs."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="caddy-check-")
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name

    def caddy(self, command, port="8080", upstream="8000", extra_env=None):
        env = {"PATH": "/usr/bin:/bin", "PORT": port, "GARMIN_MCP_PORT": upstream}
        env.update(extra_env or {})
        for name in ("HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME"):
            env[name] = os.path.join(self.tmp, name.lower())
            os.makedirs(env[name], exist_ok=True)
        return subprocess.run(
            [CADDY, command, "--config", CADDYFILE, "--adapter", "caddyfile"],
            env=env,
            cwd=self.tmp,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_validate(self):
        result = self.caddy("validate")
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        self.assertIn("Valid configuration", result.stdout + result.stderr)

    def test_adapt(self):
        result = self.caddy("adapt", port="8123", upstream="8456")
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        self.assertNotIn("not formatted", result.stderr)
        config = json.loads(result.stdout)
        self.assertTrue(config["admin"]["disabled"])
        (server,) = config["apps"]["http"]["servers"].values()
        self.assertEqual(server["listen"], [":8123"])
        self.assertEqual(server["trusted_proxies"], {"source": "static", "ranges": ["0.0.0.0/0", "::/0"]})
        self.assertEqual(server["client_ip_headers"], ["X-Real-IP"])
        proxies = list(handlers(server["routes"], "reverse_proxy"))
        self.assertEqual(len(proxies), 3)  # /healthz, /readyz, everything else
        for proxy in proxies:
            self.assertEqual(proxy["upstreams"], [{"dial": "127.0.0.1:8456"}])
            request = proxy["headers"]["request"]
            # No X-Forwarded-For reaches Python; X-Client-Ip is the caller. Origin passes through.
            self.assertEqual(request["delete"], ["X-Forwarded-For"])
            self.assertEqual(
                request["set"],
                {"Host": ["{http.reverse_proxy.upstream.hostport}"], "X-Client-Ip": ["{http.vars.client_ip}"]},
            )
            self.assertNotIn("Authorization", json.dumps(proxy))  # passed through untouched
        caps = {
            tuple(route["match"][0]["path"]): route["handle"][0]
            for route in server["routes"]
            if route["handle"][0].get("handler") == "request_body"
        }
        self.assertEqual(
            caps,
            {
                ("/consent",): {"handler": "request_body", "max_size": 16000},
                ("/setup*",): {"handler": "request_body", "max_size": 16000},
                ("/authorize",): {"handler": "request_body", "max_size": 16000},
                ("/register",): {"handler": "request_body", "max_size": 64000},
            },
        )
        # Caddy's own lines leave reverse_proxy's out (S2: its WARN line carries the whole request).
        self.assertIn("http.handlers.reverse_proxy", config["logging"]["logs"]["default"]["exclude"])
        # The access log: every request header deleted, the query string masked.
        (access,) = [log for name, log in config["logging"]["logs"].items() if name != "default"]
        self.assertEqual(access["writer"], {"output": "stdout"})
        self.assertEqual(
            access["encoder"]["fields"],
            {
                "request>headers": {"filter": "delete"},
                "request>uri": {"filter": "regexp", "regexp": "\\?.*$", "value": "?REDACTED"},
                "resp_headers>Location": {"filter": "delete"},
                "resp_headers>Set-Cookie": {"filter": "delete"},
            },
        )
        # Error answers (502, Caddy's own 413) drop the banners too.
        deleted = set()
        for handler in handlers(server["errors"]["routes"], "headers"):
            deleted.update(handler.get("response", {}).get("delete", []))
        self.assertTrue({"Server", "Via"} <= deleted, sorted(deleted))

    def test_adapt_behind_cloudflare(self):
        # compose.yaml sets EDGE_CLIENT_IP_HEADER=CF-Connecting-IP; nothing else changes.
        result = self.caddy("adapt", extra_env={"EDGE_CLIENT_IP_HEADER": "CF-Connecting-IP"})
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        (server,) = json.loads(result.stdout)["apps"]["http"]["servers"].values()
        self.assertEqual(server["client_ip_headers"], ["CF-Connecting-IP"])
        self.assertEqual(server["trusted_proxies"], {"source": "static", "ranges": ["0.0.0.0/0", "::/0"]})

    def test_adapt_with_each_platform_header(self):
        # entrypoint.sh exports one of auth_config.EDGE_HEADERS; each becomes Caddy's only client-IP header.
        for header in ("X-Real-IP", "CF-Connecting-IP", "Fly-Client-IP"):
            with self.subTest(header=header):
                result = self.caddy("adapt", extra_env={"EDGE_CLIENT_IP_HEADER": header})
                self.assertEqual(result.returncode, 0, result.stderr[-2000:])
                (server,) = json.loads(result.stdout)["apps"]["http"]["servers"].values()
                self.assertEqual(server["client_ip_headers"], [header])


@unittest.skipUnless(CADDY, "no caddy binary found")
class CaddyRun(unittest.TestCase):
    """Security review S2 (1.4.1): when a streamed answer is cut, reverse_proxy logs a WARN line with the whole
    request (query string, every header but Authorization and Cookie) on Caddy's default logger, past the access
    log's filter. The global `log default` block leaves those lines out; the access log line stays."""

    QUERY = "QSECRET" + secrets.token_hex(8)
    HEADER = "HSECRET" + secrets.token_hex(8)

    def stub_upstream(self):
        """A loopback upstream that starts a text/event-stream answer and closes it halfway. Its thread stops and
        is joined in the cleanups: a close() does not wake a blocked accept() on Linux, so it polls a stop flag."""
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(8)
        srv.settimeout(0.1)
        stop = threading.Event()

        def serve():
            while not stop.is_set():
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                except OSError:
                    return
                with conn:
                    try:
                        conn.settimeout(5)
                        conn.recv(65536)
                        conn.sendall(
                            b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nContent-Length: 1000\r\n\r\npartial"
                        )
                        stop.wait(0.2)
                    except OSError:
                        pass

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        self.addCleanup(srv.close)
        self.addCleanup(thread.join, 10)
        self.addCleanup(stop.set)
        return srv.getsockname()[1]

    @staticmethod
    def free_port():
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            return probe.getsockname()[1]

    def test_a_cut_stream_logs_no_query_string_or_header(self):
        tmp = tempfile.mkdtemp(prefix="caddy-run-")
        self.addCleanup(shutil.rmtree, tmp, True)
        upstream, port = self.stub_upstream(), self.free_port()
        env = {"PATH": "/usr/bin:/bin", "PORT": str(port), "GARMIN_MCP_PORT": str(upstream)}
        for name in ("HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME"):
            env[name] = tmp
        out_path, err_path = os.path.join(tmp, "out"), os.path.join(tmp, "err")
        with open(out_path, "wb") as out, open(err_path, "wb") as err:
            caddy = subprocess.Popen(
                [CADDY, "run", "--config", CADDYFILE, "--adapter", "caddyfile"],
                env=env,
                cwd=tmp,
                stdout=out,
                stderr=err,
            )
        try:
            deadline = time.monotonic() + 20
            while True:
                try:
                    socket.create_connection(("127.0.0.1", port), timeout=1).close()
                    break
                except OSError:
                    if time.monotonic() > deadline or caddy.poll() is not None:
                        self.fail("caddy did not start")
                    time.sleep(0.1)
            import http.client

            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            conn.request(
                "POST",
                f"/mcp?code={self.QUERY}&state=abc",
                body=b"{}",
                headers={"Content-Type": "application/json", "X-Api-Key": self.HEADER},
            )
            response = conn.getresponse()
            try:
                response.read()
            except (http.client.IncompleteRead, ConnectionResetError):
                pass
            conn.close()
            time.sleep(0.5)
        finally:
            caddy.terminate()
            caddy.wait(timeout=20)
        with open(out_path, encoding="utf-8", errors="replace") as f:
            stdout = f.read()
        with open(err_path, encoding="utf-8", errors="replace") as f:
            stderr = f.read()
        for secret in (self.QUERY, self.HEADER):
            self.assertNotIn(secret, stdout + stderr)
        self.assertIn('"uri":"/mcp?REDACTED"', stdout)  # the access log line is still written
        self.assertNotIn("http.handlers.reverse_proxy", stderr)


def handlers(node, name):
    if isinstance(node, dict):
        if node.get("handler") == name:
            yield node
        for value in node.values():
            yield from handlers(value, name)
    elif isinstance(node, list):
        for value in node:
            yield from handlers(value, name)


EDGE_CADDYFILE = os.path.join(ROOT, "config", "edge.Caddyfile")


class EdgeCaddyfile(unittest.TestCase):
    """config/edge.Caddyfile, HTTPS choice 2 (compose.caddy.yaml): automatic HTTPS for $DOMAIN, the caller's
    address set in the one header the app trusts, the caller's own address headers dropped."""

    def setUp(self):
        self.lines = [line.strip() for line in code_lines(read(EDGE_CADDYFILE))]

    def test_static(self):
        for needed in (
            "admin off",
            "persist_config off",
            'email "{$ACME_EMAIL}"',
            "{$DOMAIN} {",
            "reverse_proxy app:8080 {",
            "header_up CF-Connecting-IP {remote_host}",
            "header_up -X-Real-IP",
            "header_up -X-Forwarded-For",
            "flush_interval -1",
        ):
            self.assertIn(needed, self.lines)
        # Automatic HTTPS stays on, and nothing in the real file points at a test CA.
        for banned in ("auto_https", "local_certs", "tls internal", "acme_ca", "OWNER_SECRET", "MCP_BEARER_TOKEN"):
            self.assertNotIn(banned, "\n".join(self.lines))
        # The header the edge sets is the one compose.yaml makes the app trust.
        self.assertIn("EDGE_CLIENT_IP_HEADER: CF-Connecting-IP", read(COMPOSE))

    def test_errors_are_not_logged_with_the_request(self):
        # The app down while the edge is up (restart, upgrade, recreate): without an error route Caddy
        # logs each 502 at ERROR with the URI, its query string (the /consent request id, /authorize
        # state) and every request header but the four it redacts. The image's Caddyfile has the same route.
        site = caddy_block(self.lines, "{$DOMAIN}")
        self.assertEqual(
            caddy_block(self.lines, "handle_errors"), ["header -Server", "header -Via", 'respond "" {err.status_code}']
        )
        self.assertIn("handle_errors {", site)
        # ... plus its fixed line for a setup page reloaded while the server restarts, which this edge
        # passes through as any other answer of the app container.
        image = caddy_block(code_lines(read(CADDYFILE)), "handle_errors")
        self.assertEqual(image[:2] + image[-1:], caddy_block(self.lines, "handle_errors"))
        # No software banners on proxied answers either, and no access log in this container.
        before_proxy = site[: site.index("reverse_proxy app:8080 {")]
        self.assertIn("header -Server", before_proxy)
        self.assertIn("header -Via", before_proxy)
        site_logs = [line for line in site if line == "log" or line.startswith("log ")]
        self.assertFalse(site_logs)
        # Caddy's own lines leave reverse_proxy's out (S2), as in the image's Caddyfile.
        self.assertEqual(caddy_block(self.lines, "log default"), ["exclude http.handlers.reverse_proxy"])
        self.assertEqual(
            caddy_block(code_lines(read(CADDYFILE)), "log default"), ["exclude http.handlers.reverse_proxy"]
        )

    def test_port_80_has_no_banner(self):
        # N-7: Caddy's automatic http->https redirect sends "Server: Caddy" and the site's header -Server does not
        # reach it. An http site for DOMAIN and a catch-all one redirect the same way, without the banner.
        for opener in ("http://{$DOMAIN}", "http://"):
            self.assertEqual(caddy_block(self.lines, opener), ["header -Server", "redir https://{host}{uri} 308"])

    def test_hsts_where_https_ends(self):
        # HTTPS ends at this edge: HSTS for a year, without includeSubDomains or preload (DOMAIN may be a
        # subdomain of a domain the owner uses for other things).
        site = caddy_block(self.lines, "{$DOMAIN}")
        self.assertIn('header Strict-Transport-Security "max-age=31536000"', site)
        text = "\n".join(self.lines)
        for banned in ("includeSubDomains", "preload"):
            self.assertNotIn(banned, text)
        # The image's Caddyfile serves plain http behind Railway or a tunnel: no HSTS there (the app sets it
        # on the sign-in page when PUBLIC_URL is https).
        self.assertNotIn("Strict-Transport-Security", "\n".join(code_lines(read(CADDYFILE))))

    @unittest.skipUnless(CADDY, "no caddy binary found")
    def test_adapt(self):
        with tempfile.TemporaryDirectory(prefix="caddy-edge-") as tmp:

            def adapt(**extra):
                env = {"PATH": "/usr/bin:/bin", "HOME": tmp, "XDG_DATA_HOME": tmp, "XDG_CONFIG_HOME": tmp}
                env.update(extra)
                return subprocess.run(
                    [CADDY, "adapt", "--config", EDGE_CADDYFILE, "--adapter", "caddyfile"],
                    env=env,
                    cwd=tmp,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )

            result = adapt(DOMAIN="coach.example.com", ACME_EMAIL="")
            self.assertEqual(result.returncode, 0, result.stderr[-2000:])
            self.assertNotIn("not formatted", result.stderr)
            config = json.loads(result.stdout)
            self.assertTrue(config["admin"]["disabled"])
            servers = {tuple(s["listen"]): s for s in config["apps"]["http"]["servers"].values()}
            self.assertEqual(sorted(servers), [(":443",), (":80",)])
            server, plain = servers[(":443",)], servers[(":80",)]
            # Port 80 (N-7): DOMAIN's own http site, then the catch-all, both a 308 to https without a banner;
            # Caddy adds no redirect of its own for a name served over http.
            self.assertEqual([r.get("match") for r in plain["routes"]], [[{"host": ["coach.example.com"]}], None])
            for route in plain["routes"]:
                (redirect,) = handlers(route, "static_response")
                self.assertEqual(
                    (redirect["status_code"], redirect["headers"]["Location"]),
                    (308, ["https://{http.request.host}{http.request.uri}"]),
                )
                (strip,) = handlers(route, "headers")
                self.assertEqual(strip["response"]["delete"], ["Server"])
            self.assertNotIn("automatic_https", server)  # on: certificates and the http->https redirect
            self.assertEqual(server["routes"][0]["match"], [{"host": ["coach.example.com"]}])
            (proxy,) = handlers(server["routes"], "reverse_proxy")
            self.assertEqual(proxy["upstreams"], [{"dial": "app:8080"}])
            self.assertEqual(proxy["flush_interval"], -1)
            self.assertEqual(
                proxy["headers"]["request"],
                {
                    "set": {"Cf-Connecting-Ip": ["{http.request.remote.host}"]},
                    "delete": ["X-Real-IP", "X-Forwarded-For"],
                },
            )
            self.assertNotIn("trusted_proxies", json.dumps(server))  # no caller's header is ever trusted here
            # Error answers have a route of their own (so no ERROR line with the request) and no banners.
            errors = server["errors"]["routes"]
            self.assertEqual(
                [h["status_code"] for h in handlers(errors, "static_response")], ["{http.error.status_code}"]
            )
            for where in (errors, server["routes"]):
                deleted = set()
                for handler in handlers(where, "headers"):
                    deleted.update(handler.get("response", {}).get("delete", []))
                self.assertTrue({"Server", "Via"} <= deleted, sorted(deleted))
            # No access log; Caddy's own lines leave reverse_proxy's out (S2: its WARN line carries the request).
            self.assertEqual(config["logging"]["logs"], {"default": {"exclude": ["http.handlers.reverse_proxy"]}})
            hsts = [
                h["response"]["set"]["Strict-Transport-Security"]
                for h in handlers(server["routes"], "headers")
                if "Strict-Transport-Security" in h.get("response", {}).get("set", {})
            ]
            self.assertEqual(hsts, [["max-age=31536000"]])
            (policy,) = config["apps"]["tls"]["automation"]["policies"]
            self.assertEqual(policy["subjects"], ["coach.example.com"])
            self.assertEqual(policy["issuers"], [{"module": "acme"}])  # Let's Encrypt, no email
            # With an email, Let's Encrypt gets it (and ZeroSSL becomes the fallback).
            config = json.loads(adapt(DOMAIN="coach.example.com", ACME_EMAIL="me@example.com").stdout)
            (policy,) = config["apps"]["tls"]["automation"]["policies"]
            self.assertEqual({i.get("email") for i in policy["issuers"]}, {"me@example.com"})
            # Without DOMAIN it does not start (compose.caddy.yaml refuses an empty DOMAIN first).
            self.assertNotEqual(adapt(ACME_EMAIL="").returncode, 0)


if __name__ == "__main__":
    unittest.main()
