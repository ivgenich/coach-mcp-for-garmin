"""Behaviour tests for scripts/setup.sh against a fake docker.

Stdlib only; no network, no Docker, no port. Each case copies setup.sh into a
fresh temporary folder (the project folder) and runs it with a fake `docker`
first on PATH. The fake logs every call with all its arguments, so a secret on
a command line would show in the log. Most cases use the non-interactive mode
(SETUP_NONINTERACTIVE=1 and the SETUP_* answers); one types the answers in a
pseudo-terminal, as a person would. The time zone checks use a small zoneinfo
folder of their own (SETUP_ZONEINFO_DIR), and a curl that never reaches the
network.

Every key, secret and token here is built at run time.
"""

import base64
import io
import os
import re
import secrets
import select
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from urllib.parse import quote

try:
    import pty
except ImportError:  # not on Windows
    pty = None

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EXT = os.path.join(ROOT, "ext")
SETUP = os.path.join(ROOT, "scripts", "setup.sh")
BASH = shutil.which("bash")
GIT = shutil.which("git")
HAVE_PTY = pty is not None and os.name == "posix" and BASH is not None

sys.path.insert(0, EXT)
import auth_config

# The fake docker, a python3 script. FAKE_COMPOSE_VERSION (default 2.29.7),
# FAKE_NO_COMPOSE=1 (no compose plugin), FAKE_DOCKER_DOWN=1 (no daemon),
# FAKE_UP_FAIL=1, FAKE_APP (the app's "state health", default "running healthy";
# "none": no container), FAKE_TUNNEL (default "running"; "none": no container),
# FAKE_NO_CONN=1 (the tunnel log shows no connection), FAKE_READYZ (default
# 200), FAKE_EDGE (the Caddy edge of a domain on the server, default "none"),
# FAKE_EDGE_LOG (what docker compose logs edge prints). History search: FAKE_DB,
# FAKE_WORKER, FAKE_SCHEDULER (each "state health", default "none": no container),
# FAKE_WORKER_LOG, FAKE_SCHEDULER_LOG, FAKE_DB_VOLUME=1 (the database volume
# exists), FAKE_PGDUMP_FAIL=1, FAKE_JOBS (what psql prints for the job queue, one
# "status|count" per line separated by ";", default "done|12;queued|3"), FAKE_PSQL_FAIL=1.
# FAKE_GARMIN_STATUS and FAKE_GARMIN_STATUS_RC: what launch.py --garmin-status prints, and its exit code.
# FAKE_CHECK_CONFIG: what launch.py --check-config writes to stderr (default: the OK line).
# Images: docker image inspect finds none; FAKE_PULL_FAIL=1 (docker pull fails).
FAKE_DOCKER = r"""#!{python}
import io, os, sys, tarfile

LOG = os.environ["FAKE_LOG"]
env = os.environ.get
args = sys.argv[1:]


def log(line):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


log("docker " + " ".join(args))
if args == ["info"]:
    sys.exit(1 if env("FAKE_DOCKER_DOWN") else 0)
if args[:2] == ["volume", "inspect"]:
    sys.exit(0 if env("FAKE_DB_VOLUME") else 1)
if args[:2] == ["image", "inspect"]:
    sys.exit(1)
if args[:1] == ["pull"]:
    sys.exit(1 if env("FAKE_PULL_FAIL") else 0)
if args[:1] == ["tag"]:
    sys.exit(0)
if args[:1] != ["compose"]:
    log("UNEXPECTED")
    sys.exit(3)
a = args[1:]
if a[:2] == ["version", "--short"]:
    if env("FAKE_NO_COMPOSE"):
        sys.exit("docker: 'compose' is not a docker command.")
    print(env("FAKE_COMPOSE_VERSION", "2.29.7"))
elif a[:1] == ["up"]:
    sys.exit(1 if env("FAKE_UP_FAIL") else 0)
elif a[:1] == ["ps"]:
    app = env("FAKE_APP", "running healthy")
    if app != "none":
        print("app " + app)
    if env("FAKE_TUNNEL", "running") != "none":
        print("tunnel " + env("FAKE_TUNNEL", "running"))
    if env("FAKE_EDGE", "none") != "none":
        print("edge " + env("FAKE_EDGE"))
    for name in ("db", "worker", "scheduler"):
        if env("FAKE_" + name.upper(), "none") != "none":
            print(name + " " + env("FAKE_" + name.upper()))
elif a[:1] == ["logs"]:
    if a[-1] == "edge":
        print(env("FAKE_EDGE_LOG", ""))
    elif a[-1] == "worker":
        print(env("FAKE_WORKER_LOG", "worker: on, 1 thread(s), handlers from history_jobs, kinds sweep"))
    elif a[-1] == "scheduler":
        print(env("FAKE_SCHEDULER_LOG", "enqueue: 12 job(s) planned, 3 new"))
    elif env("FAKE_TUNNEL", "running").startswith("running") and not env("FAKE_NO_CONN"):
        print("INF Registered tunnel connection connIndex=0")
elif a[:1] == ["rm"]:
    pass
elif a[:1] == ["exec"]:
    if "pg_dump" in a:
        if env("FAKE_PGDUMP_FAIL"):
            sys.exit(1)
        sys.stdout.buffer.write(b"PGDMP fake custom-format dump")
    elif "pg_restore" in a:
        log("pg_restore stdin len=%d" % len(sys.stdin.buffer.read()))
    elif "psql" in a:
        if env("FAKE_PSQL_FAIL"):
            sys.exit(2)
        for line in env("FAKE_JOBS", "done|12;queued|3").split(";"):
            if line:
                print(line)
    elif "--garmin-status" in a:
        print(env("FAKE_GARMIN_STATUS", "Last Garmin success: 2026-12-10 08:00 UTC (just now)"))
        sys.exit(int(env("FAKE_GARMIN_STATUS_RC", "0")))
    elif "--check-config" in a:
        print("ignored on stdout")
        sys.stderr.write(env("FAKE_CHECK_CONFIG", "launch: config OK (30 read-only tools)") + "\n")
    elif "python" in a:
        print(env("FAKE_READYZ", "200"))
elif a[:1] == ["stop"]:
    pass
elif a[:1] == ["run"]:
    if "tar" in a:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            data = b"fake sign-in database"
            info = tarfile.TarInfo("./auth.sqlite")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        sys.stdout.buffer.write(buf.getvalue())
    elif "sh" in a:
        log("restore stdin len=%d" % len(sys.stdin.buffer.read()))
else:
    log("UNEXPECTED")
    sys.exit(3)
"""

ZONES = ("Europe/London", "Europe/Paris", "America/New_York", "Asia/Tokyo", "UTC")
HOST = "coach.example.com"
WANT_PREFILL = (
    "https://claude.ai/customize/connectors?modal=add-custom-connector"
    "&connectorName=Coach%20MCP%20for%20Garmin&connectorUrl=https%3A%2F%2Fcoach.example.com%2Fmcp"
)


def fake_key():
    return "k" + secrets.token_urlsafe(18) + "Z"


def fake_token():
    return "eyJ" + secrets.token_urlsafe(60).replace("-", "a").replace("_", "b")


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def env_values(path):
    out = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            if "=" in line and not line.startswith("#"):
                name, value = line.rstrip("\n").split("=", 1)
                out[name] = value
    return out


class ConnectorPrefill(unittest.TestCase):
    """setup.sh's one-click link names the connector as the setup page does (setup_page.connector_link)."""

    def test_the_prefill_matches_the_setup_page(self):
        # setup_page.py is read, not imported (it needs the server's packages): CONNECTOR_NAME is PRODUCT_NAME,
        # and CLAUDE_ADD_URL percent-encodes it the way connector_link() encodes the URL.
        with open(os.path.join(EXT, "setup_page.py"), encoding="utf-8") as f:
            text = f.read()
        name = re.search(r'(?m)^PRODUCT_NAME = "([^"]+)"$', text)
        self.assertIsNotNone(name)
        self.assertRegex(text, r"(?m)^CONNECTOR_NAME = PRODUCT_NAME$")
        self.assertIn("&connectorName={quote(CONNECTOR_NAME, safe='')}&connectorUrl=", text)
        want = (
            "https://claude.ai/customize/connectors?modal=add-custom-connector&connectorName="
            + quote(name.group(1), safe="")
            + "&connectorUrl="
            + quote("https://%s/mcp" % HOST, safe="")
        )
        self.assertEqual(WANT_PREFILL, want)
        with open(SETUP, encoding="utf-8") as f:
            self.assertIn("connectorName=%s&connectorUrl=" % quote(name.group(1), safe=""), f.read())


class Sandbox:
    """A temporary project folder with setup.sh, a fake docker and curl, and a zoneinfo folder."""

    def __init__(self):
        self.root = tempfile.mkdtemp(prefix="setup-test-")
        self.project = os.path.join(self.root, "project")
        os.makedirs(os.path.join(self.project, "scripts"))
        shutil.copy(SETUP, os.path.join(self.project, "scripts", "setup.sh"))
        self.bindir = os.path.join(self.root, "bin")
        os.makedirs(self.bindir)
        self.write_exe("docker", FAKE_DOCKER.replace("{python}", sys.executable, 1))
        # A curl that never reaches the network: it fails unless FAKE_CURL_OK=1.
        self.write_exe("curl", '#!/bin/sh\necho "curl $*" >>"$FAKE_LOG"\n[ "$FAKE_CURL_OK" = 1 ]\n')
        # A timedatectl that knows nothing, so the host's own never answers.
        self.write_exe("timedatectl", "#!/bin/sh\nexit 1\n")
        # A dig that never asks DNS (setup.sh tries it first): FAKE_DNS lists the host's
        # addresses, answered for the A query only; empty, the name does not resolve.
        # An ip that lists FAKE_LOCAL_ADDRS, or fails when FAKE_IP_FAIL=1.
        self.write_exe(
            "dig",
            '#!/bin/sh\necho "dig $*" >>"$FAKE_LOG"\n'
            'case "$*" in *" A "*) for a in $FAKE_DNS; do echo "$a"; done ;; esac\n',
        )
        self.write_exe(
            "ip",
            '#!/bin/sh\n[ "$FAKE_IP_FAIL" = 1 ] && exit 1\n'
            'for a in $FAKE_LOCAL_ADDRS; do echo "2: eth0    inet $a/24 scope global eth0"; done\n',
        )
        self.zoneinfo = os.path.join(self.root, "zoneinfo")
        for zone in ZONES:
            path = os.path.join(self.zoneinfo, zone)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(b"TZif")
        self.log_path = os.path.join(self.root, "log")
        self.env = {
            "PATH": self.bindir + os.pathsep + "/usr/bin:/bin",
            "HOME": self.root,
            "FAKE_LOG": self.log_path,
            "TERM": "dumb",
            "LC_ALL": "C",
            "SETUP_ZONEINFO_DIR": self.zoneinfo,
            "SETUP_LOCALTIME": os.path.join(self.root, "no-localtime"),
            "SETUP_ETC_TIMEZONE": os.path.join(self.root, "no-timezone"),
            "SETUP_POLL_S": "0",
            "SETUP_WAIT_S": "5",
            "SETUP_TUNNEL_WAIT_S": "0",
            "SETUP_EDGE_WAIT_S": "0",
        }

    def write_exe(self, name, text):
        path = os.path.join(self.bindir, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(path, 0o755)

    def path(self, *parts):
        return os.path.join(self.project, *parts)

    def log(self):
        if not os.path.exists(self.log_path):
            return ""
        with open(self.log_path, encoding="utf-8") as f:
            return f.read()

    def clear_log(self):
        if os.path.exists(self.log_path):
            os.remove(self.log_path)

    def run(self, extra=None, args=(), script=None):
        env = dict(self.env)
        env.update(extra or {})
        p = subprocess.run(
            [BASH, script or self.path("scripts", "setup.sh"), *args],
            env=env,
            cwd=self.root,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
        )
        return p.returncode, p.stdout + p.stderr, self.log()

    def run_pty(self, extra, answers):
        """Run setup.sh in a pseudo-terminal; for each (prompt, text) of answers, in order, type text and
        Enter 0.3 s after the prompt shows."""
        env = dict(self.env)
        env.update(extra)
        master, slave = pty.openpty()
        try:
            proc = subprocess.Popen(
                [BASH, self.path("scripts", "setup.sh")],
                env=env,
                cwd=self.root,
                stdin=slave,
                stdout=slave,
                stderr=slave,
                close_fds=True,
                start_new_session=True,
            )
            os.close(slave)
            slave = None
            out, todo, seen = b"", list(answers), 0
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                ready, _, _ = select.select([master], [], [], 0.2)
                if ready:
                    try:
                        chunk = os.read(master, 4096)
                    except OSError:  # EIO on Linux once the child side is closed
                        break
                    if not chunk:
                        break
                    out += chunk
                    if todo and todo[0][0] in out[seen:]:
                        prompt, text = todo.pop(0)
                        seen = out.index(prompt, seen) + len(prompt)
                        time.sleep(0.3)
                        os.write(master, text.encode() + b"\n")
                elif proc.poll() is not None:
                    break
            try:
                rc = proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                rc = proc.wait()
            return rc, out.decode(errors="replace"), self.log(), todo
        finally:
            if slave is not None:
                os.close(slave)
            os.close(master)

    def close(self):
        shutil.rmtree(self.root, ignore_errors=True)


@unittest.skipUnless(BASH, "needs bash on PATH")
class SetupScript(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.close)
        self.key = fake_key()
        self.token = fake_token()
        self.answers = {
            "SETUP_NONINTERACTIVE": "1",
            "SETUP_HOST": HOST,
            "SETUP_AUTH": "key",
            "SETUP_TZ": "Europe/London",
            "SETUP_KEY": self.key,
            "SETUP_TUNNEL_TOKEN": self.token,
        }

    def check(self, cond, out, log=""):
        self.assertTrue(cond, "output:\n" + out[-3000:] + "\nlog:\n" + log[-2000:])

    def install(self, **extra):
        return self.box.run(dict(self.answers, **extra))

    def secret(self):
        return env_values(self.box.path(".env"))["OWNER_SECRET"]

    def assert_no_values(self, text, *more):
        for value in (self.key, self.token, *more):
            self.assertNotIn(value, text)

    # --- install ----------------------------------------------------------------
    def test_fresh_install_key_mode(self):
        rc, out, log = self.install()
        self.check(rc == 0, out, log)
        env, tunnel = self.box.path(".env"), self.box.path("tunnel.env")
        self.assertEqual(mode(env), 0o600)
        self.assertEqual(mode(tunnel), 0o600)
        values = env_values(env)
        self.assertEqual(values["GARMIN_AUTH"], "key")
        self.assertEqual(values["PUBLIC_URL"], "https://" + HOST)
        self.assertEqual(values["REPORT_TZ"], "Europe/London")
        self.assertEqual(values["GARMIN_PERSONAL_API_KEY"], "'%s'" % self.key)
        self.assertEqual(env_values(tunnel), {"TUNNEL_TOKEN": self.token})
        secret = values["OWNER_SECRET"]
        # The server's own check accepts the secret and the origin.
        cfg, errors = auth_config.config_from_environ({"OWNER_SECRET": secret, "PUBLIC_URL": values["PUBLIC_URL"]})
        self.assertEqual(errors, [])
        self.assertIsNotNone(cfg)
        # Output to a pipe (CI, a provisioning log): the new secret is not printed, only where it is.
        # Never on a command line; the key and token never shown.
        self.assertEqual(out.count(secret), 0, out)
        self.assertNotIn("save it now", out)
        self.assertIn("A new owner secret is in .env (not printed: the output is not a terminal)", out)
        self.assertIn("grep '^OWNER_SECRET=' .env", out)
        self.assertNotIn(secret, log)
        self.assert_no_values(out)
        self.assert_no_values(log)
        self.assertIn("docker compose up -d --build", log)
        self.assertLess(log.index("docker compose version --short"), log.index("docker compose up -d --build"))
        self.assertIn("Connector URL (exactly, no trailing slash): https://coach.example.com/mcp", out)
        self.assertIn(WANT_PREFILL, out)
        self.assertIn("Bot Fight Mode off", out)
        self.assertIn("no Access application", out)
        self.assertNotIn("garmin-mcp-auth --token-path", log)
        self.assertNotIn(".setup-tmp", "".join(os.listdir(self.box.project)))

    def test_secrets_are_different_each_install(self):
        self.check(self.install()[0] == 0, "")
        first = self.secret()
        other = Sandbox()
        self.addCleanup(other.close)
        rc, out, log = other.run(self.answers)
        self.check(rc == 0, out, log)
        self.assertNotEqual(first, env_values(other.path(".env"))["OWNER_SECRET"])
        self.assertRegex(first, r"^[2-9a-hjkmnp-z]{5}(-[2-9a-hjkmnp-z]{5}){7}$")

    def test_rerun_keeps_existing_settings_and_secrets(self):
        self.check(self.install()[0] == 0, "")
        with open(self.box.path(".env"), encoding="utf-8") as f:
            before_env = f.read()
        with open(self.box.path("tunnel.env"), encoding="utf-8") as f:
            before_tunnel = f.read()
        secret = self.secret()
        self.box.clear_log()
        new_key, new_token = fake_key(), fake_token()
        rc, out, log = self.install(SETUP_KEY=new_key, SETUP_TUNNEL_TOKEN=new_token, SETUP_HOST="other.example.com")
        self.check(rc == 0, out, log)
        with open(self.box.path(".env"), encoding="utf-8") as f:
            self.assertEqual(f.read(), before_env)
        with open(self.box.path("tunnel.env"), encoding="utf-8") as f:
            self.assertEqual(f.read(), before_tunnel)
        self.assertNotIn(secret, out)
        self.assertIn("The owner secret is unchanged", out)
        self.assertIn("Kept tunnel.env.", out)
        self.assert_no_values(out + log, secret, new_key, new_token)

    def test_rerun_tightens_file_modes(self):
        self.check(self.install()[0] == 0, "")
        os.chmod(self.box.path(".env"), 0o644)
        os.chmod(self.box.path("tunnel.env"), 0o644)
        rc, out, _ = self.install()
        self.check(rc == 0 and "Made .env private" in out and "Made tunnel.env private" in out, out)
        self.assertEqual(mode(self.box.path(".env")), 0o600)
        self.assertEqual(mode(self.box.path("tunnel.env")), 0o600)

    def test_noninteractive_never_changes_an_incomplete_env(self):
        text = "OWNER_SECRET=generated-at-deploy\nGARMIN_AUTH=\nREPORT_TZ=\n"
        with open(self.box.path(".env"), "w", encoding="utf-8") as f:
            f.write(text)
        rc, out, log = self.install()
        self.check(rc == 1 and "never changes an existing .env" in out and "OWNER_SECRET" in out, out, log)
        with open(self.box.path(".env"), encoding="utf-8") as f:
            self.assertEqual(f.read(), text)
        self.assertNotIn("compose up", log)
        self.assertFalse(os.path.exists(self.box.path("tunnel.env")))

    def test_full_mode_never_starts_the_login_without_a_terminal(self):
        answers = dict(self.answers, SETUP_AUTH="full")
        del answers["SETUP_KEY"]
        rc, out, log = self.box.run(dict(answers, FAKE_READYZ="503"))
        self.check(rc == 0, out, log)
        self.assertNotIn("GARMIN_PERSONAL_API_KEY", env_values(self.box.path(".env")))
        self.assertNotIn("garmin-mcp-auth", log)
        self.assertIn("docker compose exec app garmin-mcp-auth --token-path /data/tokens", out)

    def test_old_compose_refused(self):
        for version in ("2.19.1", "v2.4.0", "1.29.2"):
            with self.subTest(version=version):
                rc, out, log = self.install(FAKE_COMPOSE_VERSION=version)
                self.check(rc == 1 and "too old" in out and "2.20 or newer" in out, out, log)
                self.assertNotIn("compose up", log)
                self.assertFalse(os.path.exists(self.box.path(".env")))
        for version in ("2.20.0", "v2.29.7", "5.7.1"):
            with self.subTest(version=version):
                self.box.clear_log()
                rc, out, log = self.install(FAKE_COMPOSE_VERSION=version)
                self.check(rc == 0, out, log)

    def test_compose_v1_only_refused(self):
        self.box.write_exe("docker-compose", "#!/bin/sh\necho 'docker-compose version 1.29.2'\n")
        rc, out, log = self.install(FAKE_NO_COMPOSE="1")
        self.check(rc == 1 and "Compose v1" in out and "not supported" in out and "compose up" not in log, out, log)

    def test_compose_missing_and_docker_down(self):
        rc, out, _ = self.install(FAKE_NO_COMPOSE="1")
        self.check(rc == 1 and "docker compose is missing" in out, out)
        rc, out, log = self.install(FAKE_DOCKER_DOWN="1")
        self.check(rc == 1 and "not running" in out and "compose up" not in log, out, log)

    def test_bad_hostnames_refused(self):
        bad = (
            "http://coach.example.com",
            "coach.example.com:8443",
            "https://coach.example.com:443",
            "coach.example.com/mcp",
            "https://coach.example.com/mcp",
            "192.168.1.10",
            "[::1]",
            "localhost",
            "user@coach.example.com",
            "coach_example.com",
            "ftp://coach.example.com",
            "",
            "-coach.example.com",
        )
        for host in bad:
            with self.subTest(host=host):
                rc, out, log = self.install(SETUP_HOST=host)
                self.check(rc == 1 and "SETUP_HOST" in out and "compose up" not in log, out, log)
                self.assertFalse(os.path.exists(self.box.path(".env")))

    def test_host_with_https_and_capitals_accepted(self):
        rc, out, log = self.install(SETUP_HOST="https://Coach.Example.com/")
        self.check(rc == 0, out, log)
        self.assertEqual(env_values(self.box.path(".env"))["PUBLIC_URL"], "https://coach.example.com")

    def test_deep_subdomain_warns(self):
        rc, out, _ = self.install(SETUP_HOST="a.coach.example.com")
        self.check(rc == 0 and "Advanced Certificate" in out, out)

    def test_bad_garmin_mode_and_key_refused(self):
        rc, out, _ = self.install(SETUP_AUTH="fulll")
        self.check(rc == 1 and "SETUP_AUTH must be key or full" in out, out)
        for key, why in (
            ("abc12", "too short"),
            ("has space in it, long enough", "spaces"),
            ("k" * 513, "too long"),
            ("quote'in-the-key-here", "'"),
        ):
            with self.subTest(why=why):
                rc, out, log = self.install(SETUP_KEY=key)
                self.check(rc == 1 and why in out and "compose up" not in log, out, log)
                self.assertNotIn(key, out)
                self.assertFalse(os.path.exists(self.box.path(".env")))

    def test_bad_tunnel_token_refused(self):
        rc, out, log = self.install(SETUP_TUNNEL_TOKEN="not a token")
        self.check(rc == 1 and "SETUP_TUNNEL_TOKEN" in out and "compose up" not in log, out, log)
        self.assertFalse(os.path.exists(self.box.path("tunnel.env")))
        # The new owner secret is not lost: the stop message says where it is, without showing it.
        self.assertIn("grep '^OWNER_SECRET=' .env", out)
        self.assertNotIn(self.secret(), out)

    def test_not_a_terminal_without_noninteractive_stops(self):
        rc, out, log = self.box.run({})
        self.check(rc == 1 and "Run this in a terminal" in out and "compose up" not in log, out, log)

    # --- time zone ----------------------------------------------------------------
    def tz_install(self, **extra):
        answers = dict(self.answers, **extra)
        answers.pop("SETUP_TZ")
        return self.box.run(answers)

    def test_time_zone_from_macos_link(self):
        link = os.path.join(self.box.root, "localtime")
        os.symlink("/var/db/timezone/zoneinfo/America/New_York", link)
        rc, out, log = self.tz_install(SETUP_LOCALTIME=link)
        self.check(rc == 0, out, log)
        self.assertEqual(env_values(self.box.path(".env"))["REPORT_TZ"], "America/New_York")

    def test_time_zone_from_linux_link(self):
        link = os.path.join(self.box.root, "localtime")
        os.symlink("/usr/share/zoneinfo/Asia/Tokyo", link)
        rc, out, log = self.tz_install(SETUP_LOCALTIME=link)
        self.check(rc == 0, out, log)
        self.assertEqual(env_values(self.box.path(".env"))["REPORT_TZ"], "Asia/Tokyo")

    def test_time_zone_from_timedatectl(self):
        self.box.write_exe("timedatectl", '#!/bin/sh\n[ "$*" = "show -p Timezone --value" ] && echo Europe/Paris\n')
        rc, out, log = self.tz_install()
        self.check(rc == 0, out, log)
        self.assertEqual(env_values(self.box.path(".env"))["REPORT_TZ"], "Europe/Paris")

    def test_time_zone_from_etc_timezone(self):
        path = os.path.join(self.box.root, "timezone")
        with open(path, "w", encoding="utf-8") as f:
            f.write("Europe/London\n")
        rc, out, log = self.tz_install(SETUP_ETC_TIMEZONE=path)
        self.check(rc == 0, out, log)
        self.assertEqual(env_values(self.box.path(".env"))["REPORT_TZ"], "Europe/London")

    def test_unknown_detected_zone_and_no_answer_stops(self):
        link = os.path.join(self.box.root, "localtime")
        os.symlink("/usr/share/zoneinfo/Mars/Base", link)
        rc, out, log = self.tz_install(SETUP_LOCALTIME=link)
        self.check(rc == 1 and "SETUP_TZ" in out and "compose up" not in log, out, log)

    def test_time_zone_is_case_exact(self):
        for zone in ("europe/london", "EUROPE/LONDON", "Europe/Atlantis", "../etc/passwd", "Europe//London"):
            with self.subTest(zone=zone):
                rc, out, log = self.install(SETUP_TZ=zone)
                self.check(rc == 1 and "SETUP_TZ" in out and "compose up" not in log, out, log)

    # --- app and tunnel state -----------------------------------------------------------
    def test_unhealthy_app_stops(self):
        rc, out, log = self.install(FAKE_APP="exited ")
        self.check(rc == 1 and "app is not healthy" in out and "docker compose logs app" in out, out, log)

    def test_up_failure_stops(self):
        rc, out, log = self.install(FAKE_UP_FAIL="1")
        self.check(rc == 1 and "docker compose up failed" in out, out, log)

    def test_tunnel_down_is_reported_and_the_rest_still_shown(self):
        rc, out, log = self.install(FAKE_TUNNEL="restarting ")
        self.check(rc == 1 and "tunnel: not running" in out and "docker compose logs tunnel" in out, out, log)
        self.assertEqual(out.count(self.secret()), 0)  # output is a pipe: not printed
        self.assertIn(WANT_PREFILL, out)

    def test_key_refused_is_reported(self):
        rc, out, log = self.install(FAKE_READYZ="503")
        self.check(rc == 1 and "Garmin refused the key" in out, out, log)

    # --- check --------------------------------------------------------------------
    def test_check_shows_names_not_values(self):
        self.check(self.install()[0] == 0, "")
        secret = self.secret()
        self.box.clear_log()
        rc, out, log = self.box.run({}, args=("--check",))
        for name in (
            "OWNER_SECRET: set",
            "GARMIN_AUTH: set",
            "GARMIN_PERSONAL_API_KEY: set",
            "REPORT_TZ: set",
            "PUBLIC_URL: set",
            "TUNNEL_TOKEN: set",
            "app: running, healthy",
            "tunnel: running, connected",
            "/readyz: 200",
        ):
            self.assertIn(name, out)
        self.assert_no_values(out + log, secret)
        self.assertNotIn("Europe/London", out)
        # This fake curl cannot reach the public URL: one problem, with a next step.
        self.check(
            rc == 1
            and "cannot reach the server's public URL" in out
            and "Next:" in out
            and "check: 1 problem(s)" in out,
            out,
            log,
        )
        # Read-only: nothing started, stopped, built or written.
        for verb in ("compose up", "compose stop", "compose run", "garmin-mcp-auth"):
            self.assertNotIn(verb, log)

    def test_check_runs_test_connector_when_reachable(self):
        self.check(self.install()[0] == 0, "")
        connector = self.box.path("scripts", "test-connector.sh")
        with open(connector, "w", encoding="utf-8") as f:
            f.write('#!/bin/sh\necho "test-connector $*" >>"$FAKE_LOG"\necho "RESULT: PASS"\n')
        os.chmod(connector, 0o755)
        rc, out, log = self.box.run({"FAKE_CURL_OK": "1"}, args=("--check",))
        self.check(rc == 0 and "check: OK" in out and "test-connector https://coach.example.com\n" in log, out, log)

    def test_check_full_mode_before_login(self):
        answers = dict(self.answers, SETUP_AUTH="full")
        del answers["SETUP_KEY"]
        self.check(self.box.run(dict(answers, FAKE_READYZ="503"))[0] == 0, "")
        rc, out, log = self.box.run({"FAKE_READYZ": "503"}, args=("--check",))
        self.check(
            rc == 1
            and "no Garmin login yet" in out
            and "docker compose exec app garmin-mcp-auth --token-path /data/tokens" in out,
            out,
            log,
        )

    def test_full_mode_while_the_server_retries_garmin_asks_for_no_login(self):
        answers = dict(self.answers, SETUP_AUTH="full")
        del answers["SETUP_KEY"]
        for args in ((), ("--check",)):
            rc, out, log = self.box.run(dict(answers, FAKE_READYZ="503 retrying"), args=args)
            self.check("Garmin did not answer when the server started" in out and "by itself" in out, out, log)
            self.assertNotIn("garmin-mcp-auth --token-path", out)
            self.assertNotIn("garmin-mcp-auth", log)

    def test_check_shows_the_last_garmin_calls(self):
        self.check(self.install()[0] == 0, "")
        rc, out, log = self.box.run({}, args=("--check",))
        self.assertIn("Garmin calls: Last Garmin success: 2026-12-10 08:00 UTC (just now)", out)
        # As the app user, like the check beside it (security review X11): not root with the container's capabilities.
        self.assertIn("docker compose exec -T --user app app python /opt/garmin-ext/launch.py --garmin-status", log)
        self.assertNotIn("The last Garmin call failed", out)
        failing = "Last Garmin success: none recorded\nLast Garmin failure: x: Garmin login missing or expired"
        rc, out, log = self.box.run({"FAKE_GARMIN_STATUS": failing, "FAKE_GARMIN_STATUS_RC": "1"}, args=("--check",))
        self.check(
            rc == 1
            and "Garmin calls: Last Garmin failure: x: Garmin login missing or expired" in out
            and "The last Garmin call failed." in out
            and "docs/garmin-login.md" in out,
            out,
            log,
        )
        # An older image without --garmin-status: a warning, not a problem.
        rc, out, log = self.box.run({"FAKE_GARMIN_STATUS": "", "FAKE_GARMIN_STATUS_RC": "2"}, args=("--check",))
        self.assertIn("Garmin calls: the app did not say", out)
        self.assertNotIn("The last Garmin call failed", out)

    def test_check_reports_the_apps_config_errors(self):
        # The app's own check, as the app user (1.4.2: its refusals, such as a guessable OWNER_SECRET, are problems).
        self.check(self.install()[0] == 0, "")
        rc, out, log = self.box.run({}, args=("--check",))
        self.assertIn("exec -T --user app app python /opt/garmin-ext/launch.py --check-config", log)
        self.assertNotIn("OWNER_SECRET is easy to guess", out)
        self.assertNotIn("ignored on stdout", out)
        line = "OWNER_SECRET is easy to guess: it is built from repeats, runs such as abc or 123, or common words."
        rc2, out, _ = self.box.run({"FAKE_CHECK_CONFIG": "launch: config error: " + line}, args=("--check",))
        self.assertIn("!!  " + line, out)
        self.assertIn("Next: Fix that setting in .env (for OWNER_SECRET: run scripts/setup.sh)", out)
        self.assertEqual(rc2, 1)
        warning = "some future warning"
        rc3, out, _ = self.box.run(
            {"FAKE_CHECK_CONFIG": "launch: config warning: " + warning + "\nlaunch: config OK (30 read-only tools)"},
            args=("--check",),
        )
        self.assertIn("!!  " + warning, out)
        self.assertNotIn("config OK", out)
        self.assertEqual(rc3, rc)  # a warning is not counted as a problem

    def weaken_secret(self):
        """Put a hand-picked OWNER_SECRET in .env (1.4.1 warned about it; 1.4.2 refuses it); returns it."""
        weak = "passwordpassword1234567890abcdef"
        path = self.box.path(".env")
        with open(path, encoding="utf-8") as f:
            text = f.read()
        text = re.sub(r"(?m)^OWNER_SECRET=.*$", "OWNER_SECRET=" + weak, text)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return weak

    def test_check_names_a_guessable_owner_secret(self):
        self.check(self.install()[0] == 0, "")
        weak = self.weaken_secret()
        rc, out, log = self.box.run({}, args=("--check",))
        self.check(rc == 1 and "OWNER_SECRET: easy to guess" in out and "Run scripts/setup.sh" in out, out, log)
        self.assertNotIn(weak, out + log)

    def test_noninteractive_rerun_leaves_a_guessable_secret_and_says_so(self):
        # SETUP_NONINTERACTIVE=1 never changes an existing .env: it stops and names the secret.
        self.check(self.install()[0] == 0, "")
        weak = self.weaken_secret()
        before = env_values(self.box.path(".env"))
        rc, out, log = self.install()
        self.check(rc == 1 and "OWNER_SECRET (easy to guess" in out and "never changes" in out, out, log)
        self.assertEqual(env_values(self.box.path(".env")), before)
        self.assertNotIn(weak, out + log)

    @unittest.skipUnless(HAVE_PTY, "needs a pty (Linux or macOS)")
    def test_interactive_rerun_replaces_a_guessable_secret(self):
        """An install upgraded from 1.4.1 with a hand-picked secret: setup.sh puts a new one in .env, says so in
        one line, and the server's own check takes the new one."""
        self.check(self.install()[0] == 0, "")
        weak = self.weaken_secret()
        answers = [
            (b"HTTPS, 1 or 2 [1]", ""),
            (b"Fill in those settings in .env", ""),
            (b"Public host name", ""),
            (b"Garmin mode, key or full [key]", ""),
            (b"Time zone, an IANA name such as Europe/London", ""),
            (b"Garmin Personal API key (Enter keeps the current one) (not shown)", ""),
            (b"History search and training plans? (needs about 1 GB more RAM) [y/N]", ""),
            (b"Keep the tunnel token in tunnel.env?", ""),
        ]
        self.box.clear_log()
        rc, out, log, left = self.box.run_pty({}, answers)
        self.check(rc == 0 and not left, out, log)
        values = env_values(self.box.path(".env"))
        new = values["OWNER_SECRET"]
        self.assertNotEqual(new, weak)
        _, errors = auth_config.config_from_environ({"OWNER_SECRET": new, "PUBLIC_URL": values["PUBLIC_URL"]})
        self.assertEqual(errors, [])
        self.assertEqual(out.count("OWNER_SECRET was easy to guess"), 1)
        self.assertIn("reconnect the connector and sign in with the new secret", out)
        self.assertNotIn(weak, out + log)
        self.assertNotIn(new, log)
        self.assertEqual(out.count(new), 1)  # on a terminal, shown once to save, as for any new secret

    def test_check_flags_missing_files_and_open_modes(self):
        rc, out, _ = self.box.run({}, args=("--check",))
        self.check(rc == 1 and ".env is missing" in out and "tunnel.env is missing" in out, out)
        self.check(self.install()[0] == 0, "")
        os.chmod(self.box.path(".env"), 0o644)
        rc, out, _ = self.box.run({}, args=("--check",))
        self.check(rc == 1 and "readable by others (mode 644)" in out and "chmod 600 .env" in out, out)

    # --- backup and restore -------------------------------------------------------
    def test_backup_stops_copies_starts_in_order(self):
        self.check(self.install()[0] == 0, "")
        self.box.clear_log()
        rc, out, log = self.box.run({}, args=("--backup",))
        self.check(rc == 0, out, log)
        calls = [
            line
            for line in log.splitlines()
            if line.startswith("docker compose ") and " ps " not in line and "version" not in line
        ]
        self.assertEqual(
            calls,
            [
                "docker compose stop app",
                "docker compose run --rm --no-deps -T --entrypoint tar app -czf - -C /data .",
                "docker compose up -d",
            ],
        )
        files = os.listdir(self.box.path("backups"))
        self.assertEqual(len(files), 1)
        self.assertRegex(files[0], r"^coach-data-\d{8}-\d{6}(-\d+)?\.tar\.gz$")
        backup = self.box.path("backups", files[0])
        self.assertEqual(mode(backup), 0o600)
        with tarfile.open(backup) as tar:
            self.assertEqual(tar.getnames(), ["./auth.sqlite"])
        self.assertIn("scripts/setup.sh --restore backups/" + files[0], out)
        self.assert_no_values(out + log, self.secret())

    def test_backup_to_a_folder_of_your_own_and_app_stopped(self):
        self.check(self.install()[0] == 0, "")
        self.box.clear_log()
        target = os.path.join(self.box.root, "safe")
        rc, out, log = self.box.run({"FAKE_APP": "exited "}, args=("--backup", target))
        self.check(rc == 0 and len(os.listdir(target)) == 1, out, log)
        # The app was not running: the backup neither stops nor starts it.
        self.assertNotIn("compose stop", log)
        self.assertNotIn("compose up", log)

    def make_backup(self, names=("./auth.sqlite",)):
        path = os.path.join(self.box.root, "backup.tar.gz")
        with tarfile.open(path, "w:gz") as tar:
            for name in names:
                data = b"x"
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        return path

    def test_restore_asks_then_stops_restores_starts(self):
        self.check(self.install()[0] == 0, "")
        backup = self.make_backup()
        self.box.clear_log()
        rc, out, log = self.box.run({"SETUP_NONINTERACTIVE": "1"}, args=("--restore", backup))
        self.check(
            rc == 1 and "SETUP_YES=1" in out and "compose stop" not in log and "compose run" not in log, out, log
        )
        rc, out, log = self.box.run({"SETUP_NONINTERACTIVE": "1", "SETUP_YES": "1"}, args=("--restore", backup))
        self.check(rc == 0, out, log)
        calls = [
            line
            for line in log.splitlines()
            if line.startswith(("docker compose stop", "docker compose run", "docker compose up", "restore"))
        ]
        self.assertEqual(
            calls,
            [
                "docker compose stop app",
                "docker compose run --rm --no-deps -T --entrypoint sh app -c "
                "find /data -mindepth 1 -delete && tar -xzf - -C /data",
                "restore stdin len=%d" % os.path.getsize(backup),
                "docker compose up -d",
            ],
        )

    def test_restore_refuses_paths_outside_the_volume(self):
        self.check(self.install()[0] == 0, "")
        self.box.clear_log()
        for names in (("../evil",), ("./ok", "./a/../../evil"), ("/etc/evil",)):
            with self.subTest(names=names):
                rc, out, log = self.box.run(
                    {"SETUP_NONINTERACTIVE": "1", "SETUP_YES": "1"}, args=("--restore", self.make_backup(names))
                )
                self.check(rc == 1 and "outside the volume" in out and "compose run" not in log, out, log)

    def test_restore_refuses_a_file_that_is_not_a_backup(self):
        self.check(self.install()[0] == 0, "")
        path = os.path.join(self.box.root, "junk.tar.gz")
        with open(path, "w", encoding="utf-8") as f:
            f.write("not a tar")
        rc, out, _ = self.box.run({"SETUP_NONINTERACTIVE": "1", "SETUP_YES": "1"}, args=("--restore", path))
        self.check(rc == 1 and "is not a .tar.gz backup" in out, out)

    def test_usage(self):
        for args in (("--restore",), ("--upgrade",), ("--check", "x"), ("--bogus",)):
            with self.subTest(args=args):
                rc, out, log = self.box.run({}, args=args)
                self.check(rc == 2 and "scripts/setup.sh --check" in out and log == "", out, log)

    # --- interactive ----------------------------------------------------------------
    @unittest.skipUnless(HAVE_PTY, "needs a pty (Linux or macOS)")
    def test_interactive_hidden_answers(self):
        link = os.path.join(self.box.root, "localtime")
        os.symlink("/var/db/timezone/zoneinfo/Europe/Paris", link)
        answers = [
            (b"HTTPS, 1 or 2 [1]", ""),
            (b"Public host name", "coach.example.com:8443"),
            (b"Public host name", HOST),
            (b"Garmin mode, key or full", ""),
            (b"Time zone, an IANA name such as Europe/London [Europe/Paris]", ""),
            (b"Garmin Personal API key (not shown)", self.key),
            (b"History search and training plans? (needs about 1 GB more RAM) [y/N]", ""),
            (b"Cloudflare tunnel token (not shown)", self.token),
        ]
        rc, out, log, left = self.box.run_pty({"SETUP_LOCALTIME": link}, answers)
        self.check(rc == 0 and not left and "Not usable: no port" in out, out, log)
        values = env_values(self.box.path(".env"))
        self.assertEqual((values["GARMIN_AUTH"], values["REPORT_TZ"]), ("key", "Europe/Paris"))
        self.assertEqual(values["GARMIN_PERSONAL_API_KEY"], "'%s'" % self.key)
        self.assertEqual(env_values(self.box.path("tunnel.env")), {"TUNNEL_TOKEN": self.token})
        # Typed at read -s prompts: the terminal never shows the key or the token.
        self.assert_no_values(out + log)
        self.assertEqual(out.count(values["OWNER_SECRET"]), 1)

    @unittest.skipUnless(HAVE_PTY, "needs a pty (Linux or macOS)")
    def test_new_secret_shown_on_a_terminal_only(self):
        # The same non-interactive install as test_fresh_install_key_mode, with the output on a terminal:
        # the new secret is shown there once. On a pipe (that test) it is not printed at all.
        rc, out, log, left = self.box.run_pty(self.answers, [])
        self.check(rc == 0 and not left, out, log)
        secret = self.secret()
        self.assertEqual(out.count(secret), 1, out)
        self.assertIn("save it now", out)
        self.assertNotIn("not printed", out)
        self.assertNotIn(secret, log)
        self.assert_no_values(out + log)

    # --- HTTPS choice 2: a domain pointed at this server ---------------------------------
    OBTAINED = '{"level":"info","logger":"tls.obtain","msg":"certificate obtained successfully","identifier":"coach.example.com"}'
    FAILED = (
        '{"level":"error","logger":"tls.obtain","msg":"could not get certificate from issuer",'
        '"identifier":"coach.example.com","error":"HTTP 400 urn:ietf:params:acme:error:dns"}'
    )

    def domain(self, **extra):
        """The answers and the fake machine for a domain install: DNS points here, the edge gets its certificate."""
        answers = dict(
            self.answers,
            SETUP_HTTPS="domain",
            SETUP_ACME_EMAIL="owner@example.com",
            FAKE_TUNNEL="none",
            FAKE_EDGE="running",
            FAKE_EDGE_LOG=self.OBTAINED,
            FAKE_DNS="203.0.113.5",
            FAKE_LOCAL_ADDRS="10.0.0.2 203.0.113.5",
        )
        del answers["SETUP_TUNNEL_TOKEN"]
        answers.update(extra)
        return answers

    def test_fresh_install_domain_mode(self):
        rc, out, log = self.box.run(self.domain())
        self.check(rc == 0, out, log)
        values = env_values(self.box.path(".env"))
        self.assertEqual(mode(self.box.path(".env")), 0o600)
        self.assertEqual(values["PUBLIC_URL"], "https://" + HOST)
        self.assertEqual(values["COMPOSE_FILE"], "compose.yaml:compose.caddy.yaml")
        self.assertEqual(values["DOMAIN"], HOST)
        self.assertEqual(values["ACME_EMAIL"], "owner@example.com")
        self.assertFalse(os.path.exists(self.box.path("tunnel.env")))  # no tunnel token asked or written
        self.assertNotIn("Tunnel token", out)
        self.assertIn("docker compose up -d --build --remove-orphans", log)
        self.assertIn("docker compose rm -sf tunnel", log)  # a tunnel from before the switch stops
        self.assertIn("dig +short +time=3 +tries=1 A coach.example.com", log)
        self.assertLess(log.index("dig "), log.index("compose up"))  # the DNS check comes before the start
        for text in (
            "coach.example.com points at this machine.",
            "Open ports 80 and 443",
            "edge: running; HTTPS certificate for coach.example.com obtained",
            "edge-certs",
            "Connector URL (exactly, no trailing slash): https://coach.example.com/mcp",
            WANT_PREFILL,
        ):
            self.assertIn(text, out)
        for text in ("Bot Fight Mode", "Cloudflare tunnel token", "Tunnel"):
            self.assertNotIn(text, out)
        # The email is personal: written to .env only, never shown.
        self.assertNotIn("owner@example.com", out + log)
        secret = values["OWNER_SECRET"]
        self.assertEqual(out.count(secret), 0)  # output is a pipe: not printed
        self.assert_no_values(out + log)

    def test_the_app_accepts_the_domain_lines(self):
        # The app reads .env whole (env_file): the three lines for compose must not upset its config check.
        self.check(self.box.run(self.domain())[0] == 0, "")
        values = {k: v.strip("'") for k, v in env_values(self.box.path(".env")).items()}
        import feature_config
        import key_mode

        self.assertEqual(feature_config.problems(values), [])
        self.assertEqual(key_mode.check(values), [])
        cfg, errors = auth_config.config_from_environ(values)
        self.assertEqual(errors, [])

    def test_domain_mode_without_email(self):
        answers = self.domain()
        del answers["SETUP_ACME_EMAIL"]
        rc, out, log = self.box.run(answers)
        self.check(rc == 0, out, log)
        self.assertEqual(env_values(self.box.path(".env"))["ACME_EMAIL"], "")

    def test_bad_choice_email_and_hosts_refused_in_domain_mode(self):
        rc, out, log = self.box.run(self.domain(SETUP_HTTPS="caddy"))
        self.check(rc == 1 and "SETUP_HTTPS must be tunnel or domain" in out and "compose up" not in log, out, log)
        for email in (
            "not-an-email",
            "me@localhost",
            "two words@example.com",
            "me@example.com\nOWNER_SECRET=x",
            "me'@example.com",
            "a@b@example.com",
        ):
            with self.subTest(email=email):
                rc, out, log = self.box.run(self.domain(SETUP_ACME_EMAIL=email))
                self.check(rc == 1 and "SETUP_ACME_EMAIL" in out and "compose up" not in log, out, log)
                self.assertFalse(os.path.exists(self.box.path(".env")))
        for host, why in (
            ("203.0.113.5", "gets no certificate here"),
            ("coach.example.com:8443", "Caddy serves HTTPS on 443"),
            ("http://coach.example.com", "Caddy gets the certificate"),
            ("localhost", "not a host name"),
        ):
            with self.subTest(host=host):
                rc, out, log = self.box.run(self.domain(SETUP_HOST=host))
                self.check(rc == 1 and why in out and "compose up" not in log, out, log)
        # A deep name needs no Cloudflare certificate here.
        rc, out, _ = self.box.run(self.domain(SETUP_HOST="a.coach.example.com"))
        self.check(rc == 0 and "Advanced Certificate" not in out, out)

    def test_dns_that_does_not_point_here_warns_but_does_not_stop(self):
        rc, out, log = self.box.run(self.domain(FAKE_DNS="198.51.100.9"))
        self.check(
            rc == 0
            and "points at 198.51.100.9, but this machine's own addresses are 10.0.0.2, 203.0.113.5." in out
            and "behind a router" in out
            and "compose up" in log,
            out,
            log,
        )
        self.box.clear_log()
        os.remove(self.box.path(".env"))
        rc, out, log = self.box.run(self.domain(FAKE_DNS=""))
        self.check(rc == 0 and "does not resolve yet" in out and "A record" in out and "compose up" in log, out, log)

    def test_a_loopback_answer_is_not_taken_for_dns(self):
        # /etc/hosts on many VPS images names the machine 127.0.1.1: that is not what Let's Encrypt sees.
        rc, out, log = self.box.run(self.domain(FAKE_DNS="127.0.1.1"))
        self.check(
            rc == 0 and "does not resolve yet" in out and "127.0.1.1" not in out and "compose up" in log, out, log
        )

    def test_an_ipv6_record_warns(self):
        rc, out, log = self.box.run(self.domain(FAKE_DNS="203.0.113.5 2001:db8::5"))
        self.check(rc == 0 and "has an IPv6 (AAAA) record" in out and "compose up" in log, out, log)

    def test_a_failing_ip_command_does_not_stop_the_dns_check(self):
        # Under pipefail a failing `ip` once ended setup.sh silently in the middle of the check.
        rc, out, log = self.box.run(self.domain(FAKE_IP_FAIL="1"))
        self.check(
            rc == 0 and "points at 203.0.113.5; make sure that is this server." in out and "compose up" in log, out, log
        )

    def test_certificate_failure_is_reported_and_the_rest_still_shown(self):
        rc, out, log = self.box.run(self.domain(FAKE_EDGE_LOG=self.FAILED))
        self.check(rc == 1 and "the certificate for coach.example.com could not be obtained" in out, out, log)
        for text in (
            "docker compose logs edge",
            "ports 80 and 443 are open",
            "rate limits",
            "Never delete the edge-certs volume",
            "Set up with 1 problem(s)",
            WANT_PREFILL,
        ):
            self.assertIn(text, out)
        self.assertEqual(out.count(self.secret()), 0)  # output is a pipe: not printed

    def test_edge_not_running_and_no_certificate_yet(self):
        rc, out, log = self.box.run(self.domain(FAKE_EDGE="restarting "))
        self.check(rc == 1 and "edge: not running (restarting)" in out and "port 80 or 443" in out, out, log)
        os.remove(self.box.path(".env"))
        rc, out, log = self.box.run(self.domain(FAKE_EDGE_LOG="", SETUP_EDGE_WAIT_S="0"))
        self.check(rc == 0 and "its log shows no certificate yet" in out, out, log)

    def test_old_compose_refused_for_a_domain_only(self):
        rc, out, log = self.box.run(self.domain(FAKE_COMPOSE_VERSION="2.23.3"))
        self.check(rc == 1 and "needs Docker Compose 2.24 or newer" in out and "compose up" not in log, out, log)
        self.assertFalse(os.path.exists(self.box.path(".env")))
        rc, out, log = self.install(FAKE_COMPOSE_VERSION="2.23.3")
        self.check(rc == 0, out, log)

    def test_rerun_keeps_the_mode_and_never_switches_without_a_terminal(self):
        self.check(self.box.run(self.domain())[0] == 0, "")
        with open(self.box.path(".env"), encoding="utf-8") as f:
            before = f.read()
        # Without SETUP_HTTPS a re-run keeps the domain that .env names, and asks for no token.
        answers = self.domain()
        del answers["SETUP_HTTPS"]
        rc, out, log = self.box.run(answers)
        self.check(rc == 0 and "The owner secret is unchanged" in out and "edge: running" in out, out, log)
        rc, out, log = self.box.run(self.domain(SETUP_HTTPS="tunnel", SETUP_TUNNEL_TOKEN=self.token))
        self.check(rc == 1 and "never changes an existing .env" in out and "COMPOSE_FILE" in out, out, log)
        with open(self.box.path(".env"), encoding="utf-8") as f:
            self.assertEqual(f.read(), before)
        self.assertFalse(os.path.exists(self.box.path("tunnel.env")))
        # And the other way: a tunnel install is never turned into a domain one.
        other = Sandbox()
        self.addCleanup(other.close)
        self.check(other.run(self.answers)[0] == 0, "")
        rc, out, log = other.run(self.domain())
        self.check(rc == 1 and "never changes an existing .env" in out and "DOMAIN" in out, out, log)
        self.assertNotIn("COMPOSE_FILE", env_values(other.path(".env")))

    def test_check_domain_mode(self):
        self.check(self.box.run(self.domain())[0] == 0, "")
        secret = self.secret()
        self.box.clear_log()
        machine = {
            "FAKE_TUNNEL": "none",
            "FAKE_EDGE": "running",
            "FAKE_EDGE_LOG": self.OBTAINED,
            "FAKE_DNS": "203.0.113.5",
            "FAKE_LOCAL_ADDRS": "203.0.113.5",
        }
        rc, out, log = self.box.run(machine, args=("--check",))
        for text in (
            "HTTPS: a domain pointed at this server",
            "DOMAIN: set, the host name in PUBLIC_URL",
            "ACME_EMAIL: set",
            "edge: running; its log shows the certificate was obtained",
            "app: running, healthy",
            "/readyz: 200",
            "coach.example.com points at this machine.",
        ):
            self.assertIn(text, out)
        self.assertNotIn("tunnel.env is missing", out)
        self.assertNotIn("TUNNEL_TOKEN", out)
        self.assert_no_values(out + log, secret, "owner@example.com")
        # The fake curl reaches nothing: one problem, with the domain's next step.
        self.check(rc == 1 and "check: 1 problem(s)" in out and "ports 80 and 443 are open" in out, out, log)
        for verb in ("compose up", "compose stop", "compose run", "compose rm"):
            self.assertNotIn(verb, log)
        rc, out, log = self.box.run(dict(machine, FAKE_EDGE_LOG=self.FAILED, FAKE_TUNNEL="running"), args=("--check",))
        self.check(
            rc == 1
            and "could not be obtained" in out
            and "although this server uses its own domain" in out
            and "docker compose rm -sf tunnel" in out
            and "check: 3 problem(s)" in out,
            out,
            log,
        )
        rc, out, log = self.box.run(dict(machine, FAKE_EDGE="none"), args=("--check",))
        self.check(rc == 1 and "edge: no container" in out, out, log)

    def test_backup_in_domain_mode_needs_no_tunnel_env(self):
        self.check(self.box.run(self.domain())[0] == 0, "")
        rc, out, log = self.box.run({"FAKE_TUNNEL": "none"}, args=("--backup",))
        self.check(
            rc == 0
            and len(os.listdir(self.box.path("backups"))) == 1
            and "It does not hold .env: keep a copy of it too" in out,
            out,
            log,
        )

    @unittest.skipUnless(HAVE_PTY, "needs a pty (Linux or macOS)")
    def test_interactive_domain_install(self):
        machine = {k: v for k, v in self.domain().items() if k.startswith("FAKE_")}
        answers = [
            (b"HTTPS, 1 or 2 [1]", "3"),
            (b"HTTPS, 1 or 2 [1]", "2"),
            (b"Domain name for the server", "203.0.113.5"),
            (b"Domain name for the server", HOST),
            (b"Email for Let's Encrypt", "nope"),
            (b"Email for Let's Encrypt", "owner@example.com"),
            (b"Garmin mode, key or full", ""),
            (b"Time zone, an IANA name such as Europe/London", "UTC"),
            (b"Garmin Personal API key (not shown)", self.key),
            (b"History search and training plans? (needs about 1 GB more RAM) [y/N]", ""),
        ]
        rc, out, log, left = self.box.run_pty(machine, answers)
        self.check(
            rc == 0
            and not left
            and "Type 1 or 2." in out
            and "gets no certificate here" in out
            and "not an email address" in out,
            out,
            log,
        )
        values = env_values(self.box.path(".env"))
        self.assertEqual(
            (values["DOMAIN"], values["ACME_EMAIL"], values["COMPOSE_FILE"]),
            (HOST, "owner@example.com", "compose.yaml:compose.caddy.yaml"),
        )
        self.assertNotIn("tunnel token", out)
        self.assertFalse(os.path.exists(self.box.path("tunnel.env")))
        self.assert_no_values(out + log)

    @unittest.skipUnless(HAVE_PTY, "needs a pty (Linux or macOS)")
    def test_interactive_switch_from_tunnel_to_domain_and_back(self):
        self.check(self.install()[0] == 0, "")
        secret = self.secret()
        machine = {k: v for k, v in self.domain().items() if k.startswith("FAKE_")}
        answers = [
            (b"HTTPS, 1 or 2 [1]", "2"),
            (b"Fill in those settings in .env", ""),
            (
                b"Domain name for the server (its DNS A record points at this machine, e.g. coach.example.com)"
                b" [coach.example.com]",
                "",
            ),
            (b"Email for Let's Encrypt (Enter for none, - to clear)", ""),
            (b"Garmin mode, key or full [key]", ""),
            (b"Time zone, an IANA name such as Europe/London [Europe/London]", ""),
            (b"Garmin Personal API key (Enter keeps the current one) (not shown)", ""),
            (b"History search and training plans? (needs about 1 GB more RAM) [y/N]", ""),
        ]
        rc, out, log, left = self.box.run_pty(machine, answers)
        self.check(rc == 0 and not left, out, log)
        values = env_values(self.box.path(".env"))
        self.assertEqual((values["DOMAIN"], values["ACME_EMAIL"], values["OWNER_SECRET"]), (HOST, "", secret))
        self.assertEqual(values["GARMIN_PERSONAL_API_KEY"], "'%s'" % self.key)
        self.assertTrue(os.path.exists(self.box.path("tunnel.env")))  # kept, in case of a way back
        self.assertIn("tunnel.env is not used with a domain on this server", out)
        self.assertIn("docker compose rm -sf tunnel", log)
        # Back to the tunnel: the three lines go, the kept token is offered.
        answers = [
            (b"HTTPS, 1 or 2 [2]", "1"),
            (b"Fill in those settings in .env", ""),
            (b"Public host name", ""),
            (b"Garmin mode, key or full [key]", ""),
            (b"Time zone, an IANA name such as Europe/London [Europe/London]", ""),
            (b"Garmin Personal API key (Enter keeps the current one) (not shown)", ""),
            (b"History search and training plans? (needs about 1 GB more RAM) [y/N]", ""),
            (b"Keep the tunnel token in tunnel.env?", ""),
        ]
        rc, out, log, left = self.box.run_pty({}, answers)
        self.check(rc == 0 and not left and "Removed COMPOSE_FILE, DOMAIN and ACME_EMAIL" in out, out, log)
        values = env_values(self.box.path(".env"))
        for name in ("COMPOSE_FILE", "DOMAIN", "ACME_EMAIL"):
            self.assertNotIn(name, values)
        self.assertEqual(values["OWNER_SECRET"], secret)
        self.assert_no_values(out + log, secret)

    # --- history search and training plans (compose.history.yaml) -------------------
    HISTORY_UP = {"FAKE_DB": "running healthy", "FAKE_WORKER": "running", "FAKE_SCHEDULER": "running"}

    def history(self, auth="key", **extra):
        answers = dict(self.answers, SETUP_HISTORY="yes", SETUP_AUTH=auth, **self.HISTORY_UP)
        if auth == "full":
            del answers["SETUP_KEY"]
        answers.update(extra)
        return self.box.run(answers)

    def read_env(self):
        with open(self.box.path(".env"), encoding="utf-8") as f:
            return f.read()

    def test_history_key_mode_turns_on_search_only(self):
        rc, out, log = self.history()
        self.check(rc == 0, out, log)
        self.assertEqual(mode(self.box.path(".env")), 0o600)
        values = env_values(self.box.path(".env"))
        self.assertEqual(values["COMPOSE_FILE"], "compose.yaml:compose.history.yaml")
        self.assertEqual(values["HISTORY_SEARCH"], "on")
        self.assertRegex(values["POSTGRES_PASSWORD"], r"^[A-Za-z0-9]{40}$")
        for name in ("PLAN_TOOLS", "PLAN_WRITES", "PLAN_TRACKING", "HISTORY_TOKEN_KEY", "DATABASE_URL"):
            self.assertNotIn(name, values)
        self.assertIn("Key mode: history search only. Training plans need GARMIN_AUTH=full", out)
        self.assertIn("db: running, healthy", out)
        self.assertIn("worker: running", out)
        self.assertIn("scheduler: running", out)
        # The database password is never shown, and never on a command line.
        self.assert_no_values(out + log, values["POSTGRES_PASSWORD"])
        self.assertNotIn(self.secret(), log)
        self.assertIn("docker compose up -d --build --remove-orphans", log)

    def test_history_full_mode_adds_plans_and_a_token_key_the_server_accepts(self):
        rc, out, log = self.history("full")
        self.check(rc == 0, out, log)
        values = env_values(self.box.path(".env"))
        self.assertEqual((values["HISTORY_SEARCH"], values["PLAN_TOOLS"]), ("on", "on"))
        self.assertNotIn("PLAN_WRITES", values)
        key = values["HISTORY_TOKEN_KEY"]
        self.assertEqual(len(base64.b64decode(key, validate=True)), 32)
        # The server's own check: the settings compose.history.yaml gives the app pass, the key is random enough.
        import feature_config

        env = {
            "GARMIN_AUTH": "full",
            "HISTORY_SEARCH": "on",
            "PLAN_TOOLS": "on",
            "HISTORY_TOKEN_KEY": key,
            "DATABASE_URL": "postgresql://coach:%s@db:5432/coach" % values["POSTGRES_PASSWORD"],
        }
        self.assertEqual(feature_config.problems(env), [])
        for role in ("worker", "enqueue"):
            worker = {k: v for k, v in env.items() if k != "PLAN_TOOLS"}
            self.assertEqual(feature_config.problems(dict(worker, ROLE=role)), [], role)
        self.assertIn("PLAN_TOOLS=on: plans are previews; nothing is written to Garmin", out)
        self.assert_no_values(out + log, key, values["POSTGRES_PASSWORD"])

    def test_history_with_a_domain(self):
        answers = self.domain(SETUP_HISTORY="yes", **self.HISTORY_UP)
        rc, out, log = self.box.run(answers)
        self.check(rc == 0, out, log)
        values = env_values(self.box.path(".env"))
        self.assertEqual(values["COMPOSE_FILE"], "compose.yaml:compose.caddy.yaml:compose.history.yaml")
        # A re-run keeps it: the domain's COMPOSE_FILE with history is a valid one.
        before = self.read_env()
        rc, out, log = self.box.run(answers)
        self.check(rc == 0 and self.read_env() == before, out, log)
        rc, out, log = self.box.run(dict(answers, SETUP_HISTORY="no"))
        self.check(rc == 0, out, log)
        self.assertEqual(env_values(self.box.path(".env"))["COMPOSE_FILE"], "compose.yaml:compose.caddy.yaml")

    def test_history_rerun_keeps_the_secrets(self):
        self.check(self.history("full")[0] == 0, "")
        first = env_values(self.box.path(".env"))
        rc, out, log = self.history("full")
        self.check(rc == 0 and "Kept the database password" in out and "Kept HISTORY_TOKEN_KEY" in out, out, log)
        again = env_values(self.box.path(".env"))
        for name in ("POSTGRES_PASSWORD", "HISTORY_TOKEN_KEY", "OWNER_SECRET"):
            self.assertEqual(first[name], again[name], name)
        # Without SETUP_HISTORY a non-interactive re-run changes nothing at all.
        before = self.read_env()
        answers = dict(self.answers, **self.HISTORY_UP)
        del answers["SETUP_KEY"]
        rc, out, log = self.box.run(dict(answers, SETUP_AUTH="full"))
        self.check(rc == 0 and self.read_env() == before and "On, as in .env" in out, out, log)

    def test_history_off_removes_the_lines_and_keeps_the_database(self):
        self.check(self.history("full")[0] == 0, "")
        with open(self.box.path(".env"), "a", encoding="utf-8") as f:
            # Each needs the history database on Docker: left in .env, the app would not start.
            f.write("CHECKIN=on\nPLAN_TRACKING=on\nACTIVITY_FEEDBACK=on\nANALYSIS_STORE=on\n")
        first = env_values(self.box.path(".env"))
        rc, out, log = self.history("full", SETUP_HISTORY="no")
        self.check(rc == 0, out, log)
        values = env_values(self.box.path(".env"))
        for name in (
            "HISTORY_SEARCH",
            "PLAN_TOOLS",
            "PLAN_TRACKING",
            "CHECKIN",
            "ACTIVITY_FEEDBACK",
            "ANALYSIS_STORE",
            "COMPOSE_FILE",
        ):
            self.assertNotIn(name, values)
        # The password stays for the kept volume, and says how to delete it.
        self.assertEqual(values["POSTGRES_PASSWORD"], first["POSTGRES_PASSWORD"])
        self.assertIn("docker volume rm project_history-db project_worker-data", out)
        self.assertIn("docker compose up -d --build --remove-orphans", log)  # db, worker and scheduler go
        # On again, with the volume there: the same password, never a new one.
        rc, out, log = self.history("full", FAKE_DB_VOLUME="1")
        self.check(rc == 0, out, log)
        self.assertEqual(env_values(self.box.path(".env"))["POSTGRES_PASSWORD"], first["POSTGRES_PASSWORD"])

    def test_history_switch_to_key_mode_removes_the_plan_lines(self):
        self.check(self.history("full")[0] == 0, "")
        with open(self.box.path(".env"), "a", encoding="utf-8") as f:
            f.write("PLAN_TRACKING=on\nACTIVITY_FEEDBACK=on\nANALYSIS_STORE=on\n")
        # A new .env with key mode in a terminal-less run means moving the old one away; here, fill it by hand.
        env = self.read_env().replace("GARMIN_AUTH=full", "GARMIN_AUTH=key")
        env += "GARMIN_PERSONAL_API_KEY='%s'\n" % self.key
        with open(self.box.path(".env"), "w", encoding="utf-8") as f:
            f.write(env)
        rc, out, log = self.history("key")
        self.check(rc == 0, out, log)
        values = env_values(self.box.path(".env"))
        self.assertNotIn("PLAN_TOOLS", values)
        self.assertNotIn("PLAN_TRACKING", values)
        self.assertNotIn("ACTIVITY_FEEDBACK", values)  # it needs PLAN_TRACKING
        self.assertEqual(values["ANALYSIS_STORE"], "on")  # the store needs only the database
        self.assertEqual(values["HISTORY_SEARCH"], "on")
        self.assertIn("Removed PLAN_TOOLS: the plan tools need full mode.", out)

    def test_history_refusals_change_nothing(self):
        rc, out, log = self.history(SETUP_HISTORY="maybe")
        self.check(rc == 1 and "SETUP_HISTORY must be yes or no" in out, out, log)
        self.assertFalse(os.path.exists(self.box.path(".env")))
        # A database volume without its password: never a new password for it.
        rc, out, log = self.history(FAKE_DB_VOLUME="1")
        self.check(
            rc == 1
            and "exists, but .env has no POSTGRES_PASSWORD" in out
            and "docker volume rm project_history-db" in out,
            out,
            log,
        )
        self.assertFalse(os.path.exists(self.box.path(".env")))
        self.assertNotIn("compose up", log)
        # PLAN_WRITES=on: turning history off would strand the plan's workouts on the calendar.
        self.check(self.history("full")[0] == 0, "")
        with open(self.box.path(".env"), "a", encoding="utf-8") as f:
            f.write("PLAN_WRITES=on\n")
        before = self.read_env()
        self.box.clear_log()
        rc, out, log = self.history("full", SETUP_HISTORY="no")
        self.check(
            rc == 1 and "--plan-cleanup" in out and self.read_env() == before and "compose up" not in log, out, log
        )
        # setup.sh leaves the user's own PLAN_WRITES=on alone when history stays on, and says so.
        rc, out, log = self.history("full")
        self.check(rc == 0 and "PLAN_WRITES=on is in .env (you set it" in out, out, log)
        self.assertEqual(env_values(self.box.path(".env"))["PLAN_WRITES"], "on")
        # A password .env cannot carry in a URL.
        env = self.read_env().replace("POSTGRES_PASSWORD=", "POSTGRES_PASSWORD=a@b:")
        with open(self.box.path(".env"), "w", encoding="utf-8") as f:
            f.write(env)
        before = self.read_env()
        rc, out, log = self.history("full")
        self.check(rc == 1 and "not 32 to 128 letters and digits" in out and self.read_env() == before, out, log)

    def test_history_never_turns_plan_writes_on(self):
        with open(SETUP, encoding="utf-8") as f:
            text = f.read()
        self.assertNotRegex(text, r"env_set \S+ PLAN_WRITES")
        self.assertNotRegex(text, r"PLAN_WRITES=on\\n")

    def test_check_history(self):
        self.check(self.history("full")[0] == 0, "")
        values = env_values(self.box.path(".env"))
        self.box.clear_log()
        rc, out, log = self.box.run(dict(self.HISTORY_UP), args=("--check",))
        for line in (
            "History search: on (COMPOSE_FILE adds compose.history.yaml)",
            "HISTORY_SEARCH: on",
            "POSTGRES_PASSWORD: set",
            "HISTORY_TOKEN_KEY: set",
            "PLAN_TOOLS: on",
            "db: running, healthy",
            "worker: running; job queue: 12 done, 3 queued",
            "scheduler: running; last run: enqueue: 12 job(s) planned, 3 new",
        ):
            self.assertIn(line, out)
        self.assertIn(
            "docker compose exec -T db psql -U coach -d coach -Atc select status, count(*) from history.jobs"
            " group by 1 order by 1",
            log,
        )
        self.assert_no_values(out + log, values["POSTGRES_PASSWORD"], values["HISTORY_TOKEN_KEY"])
        rc, out, log = self.box.run(
            {"FAKE_DB": "exited", "FAKE_WORKER": "restarting", "FAKE_SCHEDULER": "none"}, args=("--check",)
        )
        want = ("db: exited.", "worker: restarting.", "scheduler: no container.")
        self.check(rc == 1 and all(w in out for w in want), out, log)
        rc, out, log = self.box.run({**self.HISTORY_UP, "FAKE_SCHEDULER": "running unhealthy"}, args=("--check",))
        self.check(rc == 1 and "scheduler: running unhealthy." in out, out, log)
        for verb in ("compose up", "compose stop", "pg_dump"):
            self.assertNotIn(verb, log)

    def test_check_reads_the_job_queue(self):
        self.check(self.history("full")[0] == 0, "")
        self.box.clear_log()
        # A failed job is a problem; the counts come from the database, not the worker's log.
        rc, out, log = self.box.run(
            dict(self.HISTORY_UP, FAKE_JOBS="done|40;failed|2;running|1", FAKE_WORKER_LOG=""), args=("--check",)
        )
        self.check(
            "worker: running; job queue: 40 done, 2 failed, 1 running" in out
            and "worker: 2 failed job(s) in the queue." in out
            and "docs/history-worker.md" in out,
            out,
            log,
        )
        self.assertEqual(rc, 1)
        # A queue it cannot read, or an answer it does not know: said so, and never a problem.
        for extra in ({"FAKE_PSQL_FAIL": "1"}, {"FAKE_JOBS": "ERROR:  relation does not exist"}):
            with self.subTest(extra=extra):
                rc, out, log = self.box.run(dict(self.HISTORY_UP, **extra), args=("--check",))
                self.check("worker: running (job queue not readable)" in out and "failed job" not in out, out, log)
                self.assertNotIn("worker: running;", out)
        rc, out, log = self.box.run(dict(self.HISTORY_UP, FAKE_JOBS=""), args=("--check",))
        self.check("worker: running; job queue: empty" in out, out, log)
        # The same problems as with a readable queue: only the fake curl's unreachable URL.
        rc, out, log = self.box.run(dict(self.HISTORY_UP, FAKE_PSQL_FAIL="1"), args=("--check",))
        rc2, out2, log2 = self.box.run(dict(self.HISTORY_UP), args=("--check",))
        self.check(rc == rc2 and out.count("!!") == out2.count("!!"), out + out2, log)
        self.assertNotIn("taking jobs", out2)

    def test_history_never_rewrites_your_own_compose_file(self):
        self.check(self.install()[0] == 0, "")
        with open(self.box.path(".env"), "a", encoding="utf-8") as f:
            f.write("COMPOSE_FILE=compose.yaml:compose.local.yaml\n")
        # A plain re-run keeps the line, and so does --check.
        before = self.read_env()
        rc, out, log = self.install()
        self.check(rc == 0 and self.read_env() == before, out, log)
        # History on: refused, with the line to use, before anything changes.
        self.box.clear_log()
        rc, out, log = self.history()
        self.check(
            rc == 1
            and "COMPOSE_FILE=compose.yaml:compose.local.yaml:compose.history.yaml" in out
            and "Nothing was changed" in out
            and self.read_env() == before
            and "compose up" not in log,
            out,
            log,
        )
        # With that line it goes on, and keeps the line as it is.
        env = before.replace("compose.local.yaml", "compose.local.yaml:compose.history.yaml")
        with open(self.box.path(".env"), "w", encoding="utf-8") as f:
            f.write(env)
        rc, out, log = self.history()
        self.check(rc == 0 and "Kept your own COMPOSE_FILE line" in out, out, log)
        values = env_values(self.box.path(".env"))
        self.assertEqual(
            (values["COMPOSE_FILE"], values["HISTORY_SEARCH"]),
            ("compose.yaml:compose.local.yaml:compose.history.yaml", "on"),
        )
        # The order of your files is yours: a re-run takes it as it is.
        env = self.read_env().replace(
            "compose.yaml:compose.local.yaml:compose.history.yaml",
            "compose.yaml:compose.history.yaml:compose.local.yaml",
        )
        with open(self.box.path(".env"), "w", encoding="utf-8") as f:
            f.write(env)
        rc, out, log = self.history()
        self.check(rc == 0 and self.read_env() == env, out, log)
        # History off: refused too, with the line without compose.history.yaml.
        rc, out, log = self.history(SETUP_HISTORY="no")
        self.check(
            rc == 1
            and "COMPOSE_FILE=compose.yaml:compose.local.yaml and run this again" in out
            and self.read_env() == env,
            out,
            log,
        )

    def test_domain_keeps_your_own_compose_file(self):
        self.check(self.box.run(self.domain())[0] == 0, "")
        # The line docs/deploy-docker.md suggests for a compose.override.yaml of your own.
        env = self.read_env().replace(
            "COMPOSE_FILE=compose.yaml:compose.caddy.yaml",
            "COMPOSE_FILE=compose.yaml:compose.caddy.yaml:compose.override.yaml",
        )
        with open(self.box.path(".env"), "w", encoding="utf-8") as f:
            f.write(env)
        rc, out, log = self.box.run(self.domain())
        self.check(rc == 0 and self.read_env() == env, out, log)
        machine = {
            "FAKE_TUNNEL": "none",
            "FAKE_EDGE": "running",
            "FAKE_EDGE_LOG": self.OBTAINED,
            "FAKE_DNS": "203.0.113.5",
            "FAKE_LOCAL_ADDRS": "203.0.113.5",
        }
        rc, out, log = self.box.run(machine, args=("--check",))
        self.check(
            "COMPOSE_FILE: your own line (compose.yaml:compose.caddy.yaml:compose.override.yaml)" in out
            and "COMPOSE_FILE is" not in out,
            out,
            log,
        )
        rc, out, log = self.box.run(self.domain(SETUP_HISTORY="yes", **self.HISTORY_UP))
        self.check(
            rc == 1
            and "COMPOSE_FILE=compose.yaml:compose.caddy.yaml:compose.override.yaml:compose.history.yaml" in out
            and self.read_env() == env,
            out,
            log,
        )

    @unittest.skipUnless(HAVE_PTY, "needs a pty (Linux or macOS)")
    def test_interactive_switch_to_a_domain_keeps_your_own_compose_file(self):
        self.check(self.install()[0] == 0, "")
        with open(self.box.path(".env"), "a", encoding="utf-8") as f:
            f.write("COMPOSE_FILE=compose.yaml:compose.local.yaml\n")
        before = self.read_env()
        machine = {k: v for k, v in self.domain().items() if k.startswith("FAKE_")}
        answers = [
            (b"HTTPS, 1 or 2 [1]", "2"),
            (b"Fill in those settings in .env", ""),
            (b"Domain name for the server", ""),
            (b"Email for Let's Encrypt", ""),
            (b"Garmin mode, key or full [key]", ""),
            (b"Time zone, an IANA name such as Europe/London", ""),
            (b"Garmin Personal API key (Enter keeps the current one) (not shown)", ""),
            (b"History search and training plans? (needs about 1 GB more RAM) [y/N]", ""),
        ]
        self.box.clear_log()
        rc, out, log, left = self.box.run_pty(machine, answers)
        self.check(
            rc == 1
            and not left
            and "COMPOSE_FILE=compose.yaml:compose.caddy.yaml:compose.local.yaml" in out
            and "Nothing was changed" in out,
            out,
            log,
        )
        self.assertEqual(self.read_env(), before)
        self.assertNotIn("compose up", log)

    def test_key_mode_refuses_plan_writes_on(self):
        self.check(self.history("full")[0] == 0, "")
        env = self.read_env().replace("GARMIN_AUTH=full", "GARMIN_AUTH=key")
        env += "GARMIN_PERSONAL_API_KEY='%s'\nPLAN_WRITES=on\n" % self.key
        with open(self.box.path(".env"), "w", encoding="utf-8") as f:
            f.write(env)
        self.box.clear_log()
        rc, out, log = self.history("key")
        self.check(
            rc == 1
            and "PLAN_WRITES=on in .env: key mode would leave the plan's workouts" in out
            and "--plan-cleanup" in out
            and "Nothing was changed" in out,
            out,
            log,
        )
        self.assertEqual(self.read_env(), env)
        self.assertNotIn("compose up", log)

    @unittest.skipUnless(HAVE_PTY, "needs a pty (Linux or macOS)")
    def test_interactive_refusals_come_before_any_change(self):
        # Full to key with PLAN_WRITES=on: refused after the questions, before .env changes.
        self.check(self.history("full")[0] == 0, "")
        with open(self.box.path(".env"), "a", encoding="utf-8") as f:
            f.write("PLAN_WRITES=on\n")
        before = self.read_env()
        answers = [
            (b"HTTPS, 1 or 2 [1]", ""),
            (b"Keep the settings in .env as they are?", "n"),
            (b"Public host name", ""),
            (b"Garmin mode, key or full [full]", "key"),
            (b"Time zone, an IANA name such as Europe/London", "UTC"),
            (b"Garmin Personal API key (not shown)", self.key),
            (b"History search and training plans? (needs about 1 GB more RAM) [Y/n]", ""),
        ]
        self.box.clear_log()
        rc, out, log, left = self.box.run_pty(dict(self.HISTORY_UP), answers)
        self.check(
            rc == 1 and not left and "key mode would leave the plan's workouts" in out and "Nothing was changed" in out,
            out,
            log,
        )
        self.assertEqual(self.read_env(), before)
        self.assert_no_values(out + log)
        # history_precheck too: a new time zone and history on, with a database volume and no password.
        other = Sandbox()
        self.addCleanup(other.close)
        self.check(other.run(self.answers)[0] == 0, "")
        with open(other.path(".env"), encoding="utf-8") as f:
            before = f.read()
        answers = [
            (b"HTTPS, 1 or 2 [1]", ""),
            (b"Keep the settings in .env as they are?", "n"),
            (b"Public host name", ""),
            (b"Garmin mode, key or full [key]", ""),
            (b"Time zone, an IANA name such as Europe/London", "UTC"),
            (b"Garmin Personal API key (Enter keeps the current one) (not shown)", ""),
            (b"History search and training plans? (needs about 1 GB more RAM) [y/N]", "y"),
        ]
        rc, out, log, left = other.run_pty(dict(self.HISTORY_UP, FAKE_DB_VOLUME="1"), answers)
        self.check(
            rc == 1
            and not left
            and "exists, but .env has no POSTGRES_PASSWORD" in out
            and "Nothing was changed" in out,
            out,
            log,
        )
        with open(other.path(".env"), encoding="utf-8") as f:
            self.assertEqual(f.read(), before)

    def test_check_history_search_without_the_compose_file(self):
        self.check(self.install()[0] == 0, "")
        with open(self.box.path(".env"), "a", encoding="utf-8") as f:
            f.write("HISTORY_SEARCH=on\n")
        rc, out, log = self.box.run({}, args=("--check",))
        self.check(rc == 1 and "HISTORY_SEARCH=on, but COMPOSE_FILE does not add compose.history.yaml" in out, out, log)

    def test_check_checkin_without_the_compose_file(self):
        self.check(self.install()[0] == 0, "")
        rc, out, log = self.box.run({}, args=("--check",))
        self.check("CHECKIN=on" not in out, out, log)
        with open(self.box.path(".env"), "a", encoding="utf-8") as f:
            f.write("CHECKIN=on\n")
        rc, out, log = self.box.run({}, args=("--check",))
        self.check(rc == 1 and "CHECKIN=on, but COMPOSE_FILE does not add compose.history.yaml" in out, out, log)

    def test_check_store_and_feedback_without_the_compose_file(self):
        self.check(self.install()[0] == 0, "")
        with open(self.box.path(".env"), "a", encoding="utf-8") as f:
            f.write("ANALYSIS_STORE=on\nACTIVITY_FEEDBACK=on\n")
        rc, out, log = self.box.run({}, args=("--check",))
        self.check(rc == 1, out, log)
        for name in ("ANALYSIS_STORE", "ACTIVITY_FEEDBACK"):
            self.assertIn("%s=on, but COMPOSE_FILE does not add compose.history.yaml" % name, out)

    def test_check_feedback_without_plan_tracking(self):
        self.check(self.history("full")[0] == 0, "")
        with open(self.box.path(".env"), "a", encoding="utf-8") as f:
            f.write("ACTIVITY_FEEDBACK=on\n")
        rc, out, log = self.box.run({}, args=("--check",))
        self.check(rc == 1 and "ACTIVITY_FEEDBACK=on without PLAN_TRACKING=on" in out, out, log)
        with open(self.box.path(".env"), "a", encoding="utf-8") as f:
            f.write("PLAN_TRACKING=on\n")
        rc, out, log = self.box.run({}, args=("--check",))
        self.check("ACTIVITY_FEEDBACK=on without PLAN_TRACKING=on" not in out, out, log)

    def history_calls(self, log):
        return [
            line
            for line in log.splitlines()
            if line.startswith(
                (
                    "docker compose stop",
                    "docker compose run",
                    "docker compose up",
                    "docker compose exec -T db",
                    "pg_restore",
                    "restore",
                )
            )
        ]

    def test_backup_includes_the_database(self):
        self.check(self.history("full")[0] == 0, "")
        self.box.clear_log()
        rc, out, log = self.box.run(dict(self.HISTORY_UP), args=("--backup",))
        self.check(rc == 0, out, log)
        self.assertEqual(
            self.history_calls(log),
            [
                "docker compose stop app",
                "docker compose run --rm --no-deps -T --entrypoint tar app -czf - -C /data .",
                "docker compose up -d",
                "docker compose exec -T db pg_dump -U coach -d coach --format=custom",
            ],
        )
        files = sorted(os.listdir(self.box.path("backups")))
        self.assertEqual(len(files), 2, files)
        tar_name, dump_name = files
        self.assertRegex(tar_name, r"^coach-data-(\d{8}-\d{6}(-\d+)?)\.tar\.gz$")
        self.assertEqual(dump_name, "history-db-" + tar_name[len("coach-data-") : -len(".tar.gz")] + ".dump")
        for name in files:
            self.assertEqual(mode(self.box.path("backups", name)), 0o600)
        with open(self.box.path("backups", dump_name), "rb") as f:
            self.assertTrue(f.read().startswith(b"PGDMP"))
        self.assertIn("scripts/setup.sh --restore backups/" + tar_name, out)
        self.assertIn("It puts the volume back first, then the database", out)
        values = env_values(self.box.path(".env"))
        self.assert_no_values(out + log, values["POSTGRES_PASSWORD"], values["HISTORY_TOKEN_KEY"])
        # A failed dump leaves no half file.
        rc, out, log = self.box.run(dict(self.HISTORY_UP, FAKE_PGDUMP_FAIL="1"), args=("--backup",))
        self.check(rc == 1 and "The database backup failed" in out, out, log)
        self.assertFalse([n for n in os.listdir(self.box.path("backups")) if n.endswith(".part")])

    def test_restore_puts_back_the_volume_then_the_database(self):
        self.check(self.history("full")[0] == 0, "")
        self.check(self.box.run(dict(self.HISTORY_UP), args=("--backup",))[0] == 0, "")
        tar_name, dump_name = sorted(os.listdir(self.box.path("backups")))
        backup = self.box.path("backups", tar_name)
        dump = self.box.path("backups", dump_name)
        self.box.clear_log()
        rc, out, log = self.box.run(
            dict(self.HISTORY_UP, SETUP_NONINTERACTIVE="1", SETUP_YES="1"), args=("--restore", backup)
        )
        self.check(rc == 0 and "Then it replaces the history database" in out, out, log)
        size = os.path.getsize(dump)
        self.assertEqual(
            self.history_calls(log),
            [
                "docker compose stop app",
                "docker compose run --rm --no-deps -T --entrypoint sh app -c "
                "find /data -mindepth 1 -delete && tar -xzf - -C /data",
                "restore stdin len=%d" % os.path.getsize(backup),
                "docker compose stop app worker scheduler",
                "docker compose exec -T db pg_restore --list",
                "pg_restore stdin len=%d" % size,
                "docker compose exec -T db dropdb -U coach --if-exists --force coach",
                "docker compose exec -T db createdb -U coach -O coach coach",
                "docker compose exec -T db pg_restore -U coach -d coach --no-owner --exit-on-error --single-transaction",
                "pg_restore stdin len=%d" % size,
                "docker compose up -d",
            ],
        )
        # The dump alone restores the database only; it asks first, like the volume.
        self.box.clear_log()
        rc, out, log = self.box.run(dict(self.HISTORY_UP, SETUP_NONINTERACTIVE="1"), args=("--restore", dump))
        self.check(rc == 1 and "SETUP_YES=1" in out and "dropdb" not in log, out, log)
        rc, out, log = self.box.run(
            dict(self.HISTORY_UP, SETUP_NONINTERACTIVE="1", SETUP_YES="1"), args=("--restore", dump)
        )
        self.check(rc == 0 and "compose run" not in log and "dropdb" in log, out, log)

    def test_restore_refuses_a_bad_dump_and_one_without_history(self):
        self.check(self.history("full")[0] == 0, "")
        bad = os.path.join(self.box.root, "history-db-x.dump")
        with open(bad, "wb") as f:
            f.write(b"not a dump")
        self.box.clear_log()
        rc, out, log = self.box.run({"SETUP_NONINTERACTIVE": "1", "SETUP_YES": "1"}, args=("--restore", bad))
        self.check(
            rc == 1
            and "is not a database dump" in out
            and "compose" not in log.replace("docker compose version --short", ""),
            out,
            log,
        )
        good = os.path.join(self.box.root, "history-db-y.dump")
        with open(good, "wb") as f:
            f.write(b"PGDMP fake")
        self.check(self.history("full", SETUP_HISTORY="no")[0] == 0, "")
        self.box.clear_log()
        rc, out, log = self.box.run({"SETUP_NONINTERACTIVE": "1", "SETUP_YES": "1"}, args=("--restore", good))
        self.check(rc == 1 and "History search is off here" in out and "dropdb" not in log, out, log)

    @unittest.skipUnless(HAVE_PTY, "needs a pty (Linux or macOS)")
    def test_interactive_history_yes_in_full_mode(self):
        answers = [
            (b"HTTPS, 1 or 2 [1]", ""),
            (b"Public host name", HOST),
            (b"Garmin mode, key or full", "full"),
            (b"Time zone, an IANA name such as Europe/London", "UTC"),
            (b"History search and training plans? (needs about 1 GB more RAM) [y/N]", "y"),
            (b"Cloudflare tunnel token (not shown)", self.token),
            (b"Run the Garmin login now", "n"),
        ]
        rc, out, log, left = self.box.run_pty(dict(self.HISTORY_UP, FAKE_READYZ="503"), answers)
        self.check(rc == 0 and not left, out, log)
        values = env_values(self.box.path(".env"))
        self.assertEqual((values["HISTORY_SEARCH"], values["PLAN_TOOLS"]), ("on", "on"))
        self.assert_no_values(out + log, values["POSTGRES_PASSWORD"], values["HISTORY_TOKEN_KEY"])
        # Asked again on a re-run, the default is what .env has now.
        answers = [
            (b"HTTPS, 1 or 2 [1]", ""),
            (b"Keep the settings in .env as they are?", ""),
            (b"History search and training plans? (needs about 1 GB more RAM) [Y/n]", "n"),
            (b"Keep the tunnel token in tunnel.env?", ""),
            (b"Run the Garmin login now", "n"),
        ]
        rc, out, log, left = self.box.run_pty(dict(self.HISTORY_UP, FAKE_READYZ="503"), answers)
        self.check(rc == 0 and not left and "Turned off" in out, out, log)
        self.assertNotIn("HISTORY_SEARCH", env_values(self.box.path(".env")))

    # --- upgrade --------------------------------------------------------------------
    def git(self, cwd, *args):
        env = dict(
            self.box.env,
            GIT_CONFIG_NOSYSTEM="1",
            GIT_AUTHOR_NAME="t",
            GIT_AUTHOR_EMAIL="t@example.com",
            GIT_COMMITTER_NAME="t",
            GIT_COMMITTER_EMAIL="t@example.com",
        )
        subprocess.run(
            [GIT, "-c", "init.defaultBranch=main", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args],
            cwd=cwd,
            env=env,
            check=True,
            capture_output=True,
            timeout=30,
        )

    def make_clone(self, changelog_new, files=None):
        """An origin repository with tags v1.0.0 and v1.1.0, and the project folder cloned from it at v1.0.0.
        FILES: {name: (its text at v1.0.0, its text at v1.1.0)}, None for a file the tag does not have."""
        origin = os.path.join(self.box.root, "origin")
        os.makedirs(os.path.join(origin, "scripts"))
        shutil.copy(SETUP, os.path.join(origin, "scripts", "setup.sh"))
        for name, (first, _) in (files or {}).items():
            os.makedirs(os.path.dirname(os.path.join(origin, name)), exist_ok=True)
            if first is not None:
                with open(os.path.join(origin, name), "w", encoding="utf-8") as f:
                    f.write(first)
        with open(os.path.join(origin, ".gitignore"), "w", encoding="utf-8") as f:
            f.write(".env\ntunnel.env\nbackups/\n")
        with open(os.path.join(origin, "CHANGELOG.md"), "w", encoding="utf-8") as f:
            f.write("# Changelog\n\n## [1.0.0] - 2026-01-01\n\nFirst.\n")
        self.git(origin, "init", "-q")
        self.git(origin, "add", "-A")
        self.git(origin, "commit", "-q", "-m", "one")
        self.git(origin, "tag", "v1.0.0")
        with open(os.path.join(origin, "CHANGELOG.md"), "w", encoding="utf-8") as f:
            f.write(
                "# Changelog\n\n## [1.1.0] - 2026-02-01\n\n" + changelog_new + "\n\n## [1.0.0] - 2026-01-01\n\nFirst.\n"
            )
        for name, (_, second) in (files or {}).items():
            if second is None:
                os.remove(os.path.join(origin, name))
            else:
                with open(os.path.join(origin, name), "w", encoding="utf-8") as f:
                    f.write(second)
        self.git(origin, "add", "-A")
        self.git(origin, "commit", "-q", "-am", "two")
        self.git(origin, "tag", "v1.1.0")
        shutil.rmtree(self.box.project)
        self.git(self.box.root, "clone", "-q", origin, self.box.project)
        self.git(self.box.project, "checkout", "-q", "v1.0.0")
        return origin

    @unittest.skipUnless(GIT, "needs git on PATH")
    def test_upgrade_backs_up_then_checks_out_and_rebuilds(self):
        self.make_clone("- The sign-in database gets a new table.")
        self.check(self.install()[0] == 0, "")
        self.box.clear_log()
        rc, out, log = self.box.run({}, args=("--upgrade", "v1.1.0"))
        self.check(rc == 0, out, log)
        calls = [
            line
            for line in log.splitlines()
            if line.startswith(("docker compose stop", "docker compose run", "docker compose up"))
        ]
        self.assertEqual(
            calls,
            [
                "docker compose stop app",
                "docker compose run --rm --no-deps -T --entrypoint tar app -czf - -C /data .",
                "docker compose up -d",
                "docker compose up -d --build",
            ],
        )
        head = subprocess.run(
            [GIT, "describe", "--tags", "--exact-match"],
            cwd=self.box.project,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        self.assertEqual(head, "v1.1.0")
        backup = os.listdir(self.box.path("backups"))[0]
        self.assertIn("scripts/setup.sh --upgrade v1.0.0", out)
        self.assertIn("The CHANGELOG since v1.0.0 says the sign-in database changed", out)
        self.assertIn("scripts/setup.sh --restore backups/" + backup, out)
        self.assert_no_values(out + log, self.secret())

    @unittest.skipUnless(GIT, "needs git on PATH")
    def test_upgrade_backs_up_the_history_database_first(self):
        self.make_clone("- A new tool.")
        self.check(self.history("full")[0] == 0, "")
        self.box.clear_log()
        rc, out, log = self.box.run(dict(self.HISTORY_UP), args=("--upgrade", "v1.1.0"))
        self.check(rc == 0, out, log)
        dump = log.index("docker compose exec -T db pg_dump")
        self.assertLess(dump, log.index("docker compose up -d --build"))
        dump_name = [n for n in os.listdir(self.box.path("backups")) if n.endswith(".dump")][0]
        self.assertIn("scripts/setup.sh --restore backups/" + dump_name, out)

    @unittest.skipUnless(GIT, "needs git on PATH")
    def test_upgrade_without_database_change_and_rollback(self):
        self.make_clone("- A new tool.")
        self.check(self.install()[0] == 0, "")
        rc, out, log = self.box.run({}, args=("--upgrade", "v1.1.0"))
        self.check(
            rc == 0
            and "The CHANGELOG since" not in out
            and "If the CHANGELOG says the sign-in database changed" in out,
            out,
            log,
        )
        rc, out, log = self.box.run({}, args=("--upgrade", "v1.0.0"))
        self.check(rc == 0 and "scripts/setup.sh --upgrade v1.1.0" in out, out, log)

    DIGEST_FILES = {
        "compose.yaml": (None, "services:\n  app:\n    image: ${COACH_IMAGE:-ghcr.io/example/coach:1.1.0}\n"),
        "config/image-digests.txt": (None, "ghcr.io/example/coach:1.1.0@sha256:" + "ab" * 32 + "\n"),
    }

    @unittest.skipUnless(GIT, "needs git on PATH")
    def test_upgrade_pulls_the_new_image_by_its_recorded_digest(self):
        self.make_clone("- A new tool.", files=self.DIGEST_FILES)
        self.check(self.install()[0] == 0, "")
        self.box.clear_log()
        rc, out, log = self.box.run({}, args=("--upgrade", "v1.1.0"))
        self.check(rc == 0, out, log)
        pull = log.index("docker pull --quiet ghcr.io/example/coach@sha256:" + "ab" * 32)
        self.assertLess(pull, log.index("docker tag ghcr.io/example/coach@sha256:"))
        self.assertLess(pull, log.index("docker compose up -d --build"))

    @unittest.skipUnless(GIT, "needs git on PATH")
    def test_upgrade_whose_pull_fails_starts_nothing_and_says_how_to_roll_back(self):
        self.make_clone("- A new tool.", files=self.DIGEST_FILES)
        self.check(self.install()[0] == 0, "")
        self.box.clear_log()
        rc, out, log = self.box.run({"FAKE_PULL_FAIL": "1"}, args=("--upgrade", "v1.1.0"))
        self.check(
            rc == 1
            and "Could not pull ghcr.io/example/coach@sha256:" in out
            and "Nothing of v1.1.0 was started" in out
            and "docker compose up -d --build" not in log,
            out,
            log,
        )
        self.assertIn("Roll back, if you need to", out)
        self.assertIn("scripts/setup.sh --upgrade v1.0.0", out)
        self.assertIn("If the CHANGELOG says the sign-in database changed, also run: scripts/setup.sh --restore", out)
        self.assertNotIn("Done: now at", out)

    @unittest.skipUnless(GIT, "needs git on PATH")
    def test_install_whose_pull_fails_stops(self):
        self.make_clone("- A new tool.", files=self.DIGEST_FILES)
        self.git(self.box.project, "checkout", "-q", "v1.1.0")
        rc, out, log = self.install(FAKE_PULL_FAIL="1")
        self.check(
            rc == 1
            and "Could not pull ghcr.io/example/coach@sha256:" in out
            and "Nothing was started." in out
            and "docker compose up" not in log,
            out,
            log,
        )

    @unittest.skipUnless(GIT, "needs git on PATH")
    def test_upgrade_refuses_local_changes_and_unknown_tags(self):
        self.make_clone("- A new tool.")
        self.check(self.install()[0] == 0, "")
        with open(self.box.path("CHANGELOG.md"), "a", encoding="utf-8") as f:
            f.write("local edit\n")
        self.box.clear_log()
        rc, out, log = self.box.run({}, args=("--upgrade", "v1.1.0"))
        self.check(rc == 1 and "local changes" in out and "compose" not in log, out, log)
        self.git(self.box.project, "checkout", "-q", "--", "CHANGELOG.md")
        rc, out, log = self.box.run({}, args=("--upgrade", "v9.9.9"))
        self.check(rc == 1 and "There is no tag v9.9.9" in out and "compose up -d --build" not in log, out, log)
        rc, out, log = self.box.run({}, args=("--upgrade", "-x"))
        self.check(rc == 1 and "Not a tag name" in out, out, log)

    def test_upgrade_needs_a_git_clone(self):
        self.check(self.install()[0] == 0, "")
        self.box.env["GIT_CEILING_DIRECTORIES"] = self.box.root
        rc, out, log = self.box.run({}, args=("--upgrade", "v1.1.0"))
        self.check(rc == 1 and "not a git clone" in out and "compose run" not in log, out, log)


class OwnerPiecesInBash(unittest.TestCase):
    """setup.sh's owner_pieces is ext/auth_config.py's bearer_pieces in bash: the same count on every value, so
    setup.sh refuses (and replaces) exactly the OWNER_SECRET values the server refuses from 1.4.2."""

    @classmethod
    def setUpClass(cls):
        text = open(SETUP, encoding="utf-8").read()

        def function(name):
            m = re.search(r"(?ms)^%s\(\) \{\n.*?^\}\n" % re.escape(name), text)
            if m is None:
                m = re.search(r"(?m)^%s\(\) \{.*\}$" % re.escape(name), text)
            return m.group(0) + "\n"

        words = re.search(r"(?m)^WEAK_WORDS=\(.*\)$", text).group(0)
        cls.words = words[len("WEAK_WORDS=(") : -1].split()
        cls.prelude = (
            words
            + "\nPIECES=0\n"
            + "".join(
                function(n)
                for n in ("lower_to", "lower", "trim", "owner_pieces", "secret_shape_ok", "secret_ok", "secret_weak")
            )
        )
        cls.function = staticmethod(function)

    def bash(self, values, body):
        script = self.prelude + "while IFS= read -r v; do " + body + "; done\n"
        p = subprocess.run(
            [BASH, "-c", script], input="".join(v + "\n" for v in values), capture_output=True, text=True, timeout=300
        )
        self.assertEqual(p.stderr, "")
        return p.stdout.splitlines()

    def values(self):
        import random

        rng = random.Random(11)
        out = [
            "passwordpassword1234567890abcdef",
            "abcdefghijklaaaaaaaaaaaaaaaaaaaa",
            "qwertyuiopasdfghjklzxcvbnm123456",
            "Zk3$Wq9!Lm2^Tx7abcdefghijklmnopq",
            "Zk3$Wq9!Lm2^Tx" + "abcdefghijklmnopqr",
            "ababababcdcdcdcd9876543210ZYXWVU",
            "AdminLoginGarminCoachTestToken!!",
            "q7Xk2m9W:zL!" * 3,
            "*?[]'\"\\ $`{}()|&;<>~#%^=+,.:/@" * 2,
            "a",
            "",
        ]
        alphabets = (
            "23456789abcdefghjkmnpqrstuvwxyz",
            "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
            "".join(chr(c) for c in range(32, 127)),
            "abcdeABC123",  # few letters: many runs and repeats
        )
        for _ in range(150):
            alphabet = rng.choice(alphabets)
            out.append("".join(rng.choice(alphabet) for _ in range(rng.randint(30, 70))).strip() or "x")
        return out

    def test_the_secret_never_leaves_the_shell(self):
        """Review 1.4.2 R1 F8: owner_pieces and lower_to start no process: no pipe, no command substitution, no
        external command (tr), so the secret is never on a pipe or in another process."""
        for name in ("owner_pieces", "lower_to"):
            body = self.function(name).split("\n", 1)[1]
            with self.subTest(function=name):
                self.assertNotRegex(body, r"(?<!\|)\|(?!\|)")  # a pipe; || is fine
                self.assertNotRegex(body, r"\$\((?!\()")  # command substitution; $(( )) is arithmetic
                self.assertNotIn("`", body)
                self.assertNotRegex(body, r"\b(tr|awk|sed|cut|head|tail|grep|od|xxd)\b")

    def test_lower_to_is_ascii_lower_in_any_locale(self):
        values = ["AbC-XYZ_09 !~", "ÀÉ", "ZzAa", "", "[A-Z]*?", "I\\İ"]
        for locale in ("C", "en_US.UTF-8", "tr_TR.UTF-8"):
            with self.subTest(locale=locale):
                p = subprocess.run(
                    [
                        BASH,
                        "-c",
                        self.prelude + 'while IFS= read -r v; do lower_to out "$v"; printf "%s\\n" "$out"; done',
                    ],
                    input="".join(v + "\n" for v in values),
                    capture_output=True,
                    text=True,
                    timeout=60,
                    env=dict(os.environ, LC_ALL=locale),
                )
                self.assertEqual([e for e in p.stderr.splitlines() if "setlocale" not in e], [])  # no locale: C
                want = ["".join(c.lower() if "A" <= c <= "Z" else c for c in v) for v in values]
                self.assertEqual(p.stdout.split("\n")[:-1], want)

    def test_the_word_list_is_the_servers(self):
        self.assertEqual(tuple(self.words), auth_config.WEAK_WORDS)

    def test_the_same_count_as_the_server(self):
        values = self.values()
        got = self.bash(values, 'owner_pieces "$v"; echo "$PIECES"')
        self.assertEqual([int(x) for x in got], [auth_config.bearer_pieces(v) for v in values])

    def test_ok_and_weak_match_the_servers_errors(self):
        values = self.values()
        got = self.bash(
            values, 'if secret_ok "$v"; then echo ok; elif secret_weak "$v"; then echo weak; else echo bad; fi'
        )
        for value, verdict in zip(values, got):
            errors = auth_config._owner_value_errors(value)
            want = "ok" if not errors else ("weak" if errors == [auth_config.ERR_A17] else "bad")
            self.assertEqual(verdict, want, value)


class SetupScriptText(unittest.TestCase):
    """Static rules for the script's text."""

    def setUp(self):
        with open(SETUP, encoding="utf-8") as f:
            self.text = f.read()

    def test_no_xtrace_and_secrets_read_hidden(self):
        self.assertIn("set +x", self.text)
        self.assertNotRegex(self.text, r"(?m)^\s*set -[a-z]*x")
        self.assertIn("IFS= read -rs", self.text)

    def test_no_registry_image_but_the_project(self):
        # The backup uses the app's own image; no pulled helper image (alpine, busybox, ...). The one pull
        # is the project's own image, named by the compose file, at the digest config/image-digests.txt
        # records for it (pull_by_digest; scripts/tests/test_image_digests.py).
        pull = 'docker pull --quiet "${img%:*}@$d"'
        self.assertEqual(self.text.count(pull), 1)
        text = self.text.replace(pull, "")
        for name in ("alpine", "busybox", "docker run", "docker pull", "ghcr.io", "docker push"):
            self.assertNotIn(name, text)

    def test_executable(self):
        self.assertTrue(os.access(SETUP, os.X_OK))

    def test_backups_stay_out_of_git_and_the_image(self):
        # --backup writes the Garmin login and the sign-ins to backups/ by default.
        for name in (".gitignore", ".dockerignore"):
            with open(os.path.join(ROOT, name), encoding="utf-8") as f:
                lines = [line.strip() for line in f]
            with self.subTest(file=name):
                self.assertIn("backups/", lines)

    def test_whole_script_is_read_before_it_runs(self):
        # --upgrade checks out another version of this file while it runs.
        self.assertTrue(self.text.endswith('\nmain "$@"; exit $?\n'))


if __name__ == "__main__":
    unittest.main()
