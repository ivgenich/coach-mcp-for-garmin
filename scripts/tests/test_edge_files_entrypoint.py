"""Edge files' checks: entrypoint.sh (port, features, edge header, users, backoff)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

# The support module sits beside this file: found also when the file is run by path (ci-local.sh --changed).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_edge_files_support import (
    CADDYFILE,
    EXT,
    ROOT,
    read,
    shell_function,
)

# sh, and dash (the image's /bin/sh) where it is installed.
SHELLS = [name for name in ("sh", "dash") if shutil.which(name)]


@unittest.skipUnless(SHELLS, "needs sh on PATH")
class EntrypointPort(unittest.TestCase):
    """entrypoint.sh refuses a PORT Caddy cannot listen on, or the internal
    garmin-mcp port, before anything starts. Its settings block, from the PORT
    line to the Garmin credentials check, runs on its own with each shell."""

    def setUp(self):
        text = read(os.path.join(ROOT, "entrypoint.sh"))
        start = text.index('PORT="${PORT:-8080}"')
        self.block = text[start : text.index("# --- Garmin credentials", start)]
        self.code = [line for line in text.splitlines() if not line.lstrip().startswith("#")]

    def run_block(self, port):
        """(return code, stdout, stderr), the same from every shell in SHELLS."""
        env = {"PATH": os.environ.get("PATH", "")}
        if port is not None:
            env["PORT"] = port
        script = (
            'set -eu\nlog() { echo "entrypoint: $*" >&2; }\ndie() {\n\tlog "FATAL: $*"\n\texit 1\n}\n'
            + self.block
            + 'printf "%s" "$PORT"\n'
        )
        results = {
            shell: subprocess.run(
                [shell, "-c", script], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30
            )
            for shell in SHELLS
        }
        outcomes = {(p.returncode, p.stdout, p.stderr) for p in results.values()}
        self.assertEqual(len(outcomes), 1, results)
        return results[SHELLS[0]]

    def test_good_ports_start(self):
        for port, used in (
            (None, "8080"),
            ("", "8080"),
            ("8080", "8080"),
            ("1", "1"),
            ("443", "443"),
            ("7999", "7999"),
            ("8001", "8001"),
            ("65535", "65535"),
        ):
            with self.subTest(port=port):
                proc = self.run_block(port)
                self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, used, ""))

    def test_bad_ports_stop_with_a_line_naming_port(self):
        for port in (
            "0",
            "65536",
            "99999",
            "123456",
            "08080",
            "-1",
            "+80",
            "80 80",
            " 8080",
            "8080\n",
            "abc",
            "8080x",
            "1e3",
        ):
            with self.subTest(port=port):
                proc = self.run_block(port)
                self.assertEqual((proc.returncode, proc.stdout), (1, ""))
                self.assertEqual(
                    proc.stderr,
                    "entrypoint: FATAL: PORT must be a whole number from 1 to 65535. "
                    "Unset it (the default is 8080) or fix it (Railway: service variables; "
                    "Docker: compose.yaml).\n",
                )

    def test_the_internal_port_is_refused(self):
        proc = self.run_block("8000")
        self.assertEqual((proc.returncode, proc.stdout), (1, ""))
        self.assertTrue(
            proc.stderr.startswith("entrypoint: FATAL: PORT must not be 8000: that is garmin-mcp's internal port"),
            proc.stderr,
        )

    def test_checked_before_anything_starts(self):
        def first(needle):
            return next(i for i, line in enumerate(self.code) if needle in line)

        check = first('[ "$PORT" -ne "$GARMIN_MCP_PORT" ] ||')
        for later in ("launch.py --check-config", "while :", "caddy run"):
            with self.subTest(later=later):
                self.assertLess(check, first(later))


@unittest.skipUnless(SHELLS, "needs sh on PATH")
class EntrypointFeatures(unittest.TestCase):
    """The optional features in entrypoint.sh: ROLE=worker and ROLE=enqueue replace the script with their
    module after the config check, and Caddy starts without any feature secret (feature_config.SECRET_ENVS)."""

    def setUp(self):
        self.text = read(os.path.join(ROOT, "entrypoint.sh"))
        self.code = [line.strip() for line in self.text.splitlines() if not line.lstrip().startswith("#")]

    CADDY_ENV = {"PATH", "HOME", "PORT", "GARMIN_MCP_PORT", "EDGE_CLIENT_IP_HEADER"}

    def caddy_line(self):
        (caddy,) = [line for line in self.code if "caddy run" in line]
        return caddy

    def test_caddy_gets_only_the_names_it_needs(self):
        # Security review S11: an empty environment plus a list of names, not a list of names to remove, so a
        # secret a later release adds cannot reach Caddy by being forgotten here.
        caddy = self.caddy_line()
        self.assertTrue(caddy.startswith("exec env -i "), caddy)
        words = caddy.split(" setpriv ", 1)[0].split()[3:]
        self.assertEqual({w.split("=", 1)[0] for w in words}, self.CADDY_ENV)
        self.assertNotIn(" -u ", caddy)

    def test_the_caddyfile_reads_only_names_caddy_gets(self):
        names = set(re.findall(r"\{\$([A-Z_]+)", read(os.path.join(ROOT, "Caddyfile"))))
        self.assertEqual(names, {"PORT", "GARMIN_MCP_PORT", "EDGE_CLIENT_IP_HEADER"})
        self.assertLessEqual(names, self.CADDY_ENV)

    def test_caddy_starts_with_no_secret(self):
        import feature_config
        import telemetry

        with tempfile.TemporaryDirectory() as tmp:
            stub = os.path.join(tmp, "setpriv")
            with open(stub, "w", encoding="utf-8") as f:
                f.write(f"#!{sys.executable}\nimport json, os\nprint(json.dumps(dict(os.environ)))\n")
            os.chmod(stub, 0o755)
            secrets_now = {
                "OWNER_SECRET",
                "MCP_BEARER_TOKEN",
                "GARMIN_PERSONAL_API_KEY",
                "POSTGRES_PASSWORD",
                "PGPASSWORD",
                "LANGFUSE_SECRET_KEY",
                "LANGFUSE_PUBLIC_KEY",
                "A_SECRET_OF_A_LATER_RELEASE",
                telemetry.HEADERS_ENV,
                *telemetry.SIGNAL_HEADERS_ENV,
                *feature_config.SECRET_ENVS,
            }
            env = {name: "fake-" + os.urandom(6).hex() for name in secrets_now}
            env.update(
                PATH=tmp + ":/usr/bin:/bin", PORT="8080", GARMIN_MCP_PORT="8000", EDGE_CLIENT_IP_HEADER="X-Real-IP"
            )
            result = subprocess.run(
                ["sh", "-c", self.caddy_line()], env=env, capture_output=True, text=True, timeout=30
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        got = json.loads(result.stdout)
        # Python's C-locale coercion (PEP 538) and macOS add these two to the stub's own process.
        for added in ("LC_CTYPE", "__CF_USER_TEXT_ENCODING"):
            got.pop(added, None)
        self.assertEqual(set(got), self.CADDY_ENV)
        self.assertEqual(
            (got["HOME"], got["PORT"], got["GARMIN_MCP_PORT"], got["EDGE_CLIENT_IP_HEADER"]),
            ("/home/caddy", "8080", "8000", "X-Real-IP"),
        )

    def run_role_block(self, role, shell):
        start = self.text.index("role=$(printf")
        block = self.text[start : self.text.index("esac", start) + 4]
        with tempfile.TemporaryDirectory() as tmp:
            stub = os.path.join(tmp, "python")
            with open(stub, "w", encoding="utf-8") as f:
                f.write('#!/bin/sh\necho "ran $*"\n')
            os.chmod(stub, 0o755)
            env = {"PATH": tmp + os.pathsep + os.environ.get("PATH", "")}
            if role is not None:
                env["ROLE"] = role
            # run_as (tested on its own below) without setpriv: drop the user, exec the rest.
            script = (
                'set -eu\nlog() { echo "entrypoint: $*" >&2; }\nrun_as() { shift; exec "$@"; }\n'
                + block
                + '\necho "went on"\n'
            )
            return subprocess.run(
                [shell, "-c", script], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30
            )

    def test_roles(self):
        for shell in SHELLS:
            for role, expected in (
                (None, "went on\n"),
                ("", "went on\n"),
                ("app", "went on\n"),
                ("worker", "ran /opt/garmin-ext/worker.py\n"),
                (" Worker ", "ran /opt/garmin-ext/worker.py\n"),
                ("enqueue", "ran /opt/garmin-ext/enqueue.py\n"),
            ):
                with self.subTest(shell=shell, role=role):
                    proc = self.run_role_block(role, shell)
                    self.assertEqual((proc.returncode, proc.stdout), (0, expected), proc.stderr)

    def test_roles_start_after_the_check_and_before_the_server(self):
        def first(needle):
            return next(i for i, line in enumerate(self.code) if needle in line)

        role = first('case "$role" in')
        self.assertLess(first("launch.py --check-config"), role)
        for later in ("mkdir -p", "while :", "caddy run"):
            with self.subTest(later=later):
                self.assertLess(role, first(later))


@unittest.skipUnless(SHELLS, "needs sh on PATH")
class EntrypointEdgeHeader(unittest.TestCase):
    """entrypoint.sh exports the client-IP header that Python picks (launch.py --check-config --print-edge-header,
    auth_config.effective_edge_header) and nothing else: Caddy pastes it into the Caddyfile as text. The block from
    the config check to the export runs on its own, with run_as standing in for the real check."""

    def setUp(self):
        text = read(os.path.join(ROOT, "entrypoint.sh"))
        start = text.index("edge_header=$(")
        self.block = text[start : text.index("# --- ROLE=worker", start)]
        self.text = text

    def run_block(self, check, env=None):
        """(code, stdout, stderr), the same from every shell; `check` is the shell code run_as runs."""
        script = (
            'set -eu\nlog() { echo "entrypoint: $*" >&2; }\ndie() {\n\tlog "FATAL: $*"\n\texit 1\n}\n'
            f"run_as() {{\n{check}\n}}\n" + self.block + 'printf "%s" "$EDGE_CLIENT_IP_HEADER"\n'
        )
        full = {"PATH": os.environ.get("PATH", ""), **(env or {})}
        results = {
            shell: subprocess.run(
                [shell, "-c", script], env=full, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60
            )
            for shell in SHELLS
        }
        outcomes = {(p.returncode, p.stdout, p.stderr) for p in results.values()}
        self.assertEqual(len(outcomes), 1, results)
        return results[SHELLS[0]]

    def test_exports_pythons_answer_on_each_platform(self):
        python = (
            f'"{sys.executable}" -I -c "import os, sys; sys.path.insert(0, sys.argv[1]); import auth_config; '
            f'print(auth_config.effective_edge_header(os.environ))" "{EXT}"'
        )
        cases = (
            ({}, "X-Real-IP"),
            ({"RAILWAY_SERVICE_ID": "svc"}, "X-Real-IP"),
            ({"RENDER": "true", "RENDER_SERVICE_ID": "srv"}, "CF-Connecting-IP"),
            ({"FLY_APP_NAME": "app", "FLY_MACHINE_ID": "m"}, "Fly-Client-IP"),
            ({"EDGE_CLIENT_IP_HEADER": "CF-Connecting-IP"}, "CF-Connecting-IP"),
        )
        for env, header in cases:
            with self.subTest(env=env):
                proc = self.run_block(python, env)
                self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, header, ""))

    def test_anything_but_the_fixed_names_stops_the_start(self):
        for printed in (
            "",
            "x-real-ip",
            "X-Forwarded-For",
            "True-Client-IP",
            "X-Real-IP }",
            "{$HOME}",
            "X-Real-IP\nadmin localhost:2019",
            "X-Real-IP CF-Connecting-IP",
        ):
            with self.subTest(printed=printed):
                proc = self.run_block(f"printf '%s\\n' '{printed}'")
                self.assertEqual((proc.returncode, proc.stdout), (1, ""))
                self.assertEqual(
                    proc.stderr,
                    "entrypoint: FATAL: the configuration check named no known client-IP "
                    "header; refusing to start Caddy with it.\n",
                )

    def test_a_failed_check_stops_before_the_export(self):
        proc = self.run_block("echo 'launch: config error: x' >&2; return 1")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")
        self.assertIn("entrypoint: FATAL: configuration check failed", proc.stderr)

    def test_the_whitelist_is_python_s_list(self):
        sys.path.insert(0, EXT)
        try:
            import auth_config
        finally:
            sys.path.remove(EXT)
        (line,) = [x.strip() for x in self.block.splitlines() if x.strip().startswith("X-Real-IP |")]
        self.assertEqual(line, " | ".join(auth_config.EDGE_HEADERS) + ") ;;")
        # The Caddyfile reads only the variable, which the entrypoint always exports before Caddy starts.
        self.assertLess(self.text.index("export EDGE_CLIENT_IP_HEADER"), self.text.index("caddy run"))
        self.assertIn("client_ip_headers {$EDGE_CLIENT_IP_HEADER:X-Real-IP}", read(CADDYFILE))
        self.assertNotIn("-u EDGE_CLIENT_IP_HEADER", self.text)


@unittest.skipUnless(SHELLS, "needs sh on PATH")
class EntrypointUsers(unittest.TestCase):
    """The server runs as app and Caddy as caddy; the script stays root only to give app the /data volume."""

    def setUp(self):
        self.text = read(os.path.join(ROOT, "entrypoint.sh"))
        self.code = [line.strip() for line in self.text.splitlines() if not line.lstrip().startswith("#")]

    def test_run_as_drops_to_the_user_with_setpriv(self):
        with tempfile.TemporaryDirectory() as tmp:
            stub = os.path.join(tmp, "setpriv")
            with open(stub, "w", encoding="utf-8") as f:
                f.write('#!/bin/sh\necho "HOME=$HOME"\nfor a in "$@"; do echo "$a"; done\n')
            os.chmod(stub, 0o755)
            script = shell_function(self.text, "run_as") + 'run_as app python /opt/x.py --flag\necho "not replaced"\n'
            for shell in SHELLS:
                with self.subTest(shell=shell):
                    proc = subprocess.run(
                        [shell, "-c", script],
                        env={"PATH": tmp + os.pathsep + "/usr/bin:/bin"},
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertEqual(
                        proc.stdout.splitlines(),
                        [
                            "HOME=/home/app",
                            "--reuid=app",
                            "--regid=app",
                            "--init-groups",
                            "--no-new-privs",
                            "--",
                            "python",
                            "/opt/x.py",
                            "--flag",
                        ],
                    )

    def test_every_program_runs_unprivileged(self):
        # own_data's helper is the one program that runs as root (it gives app the /data volume).
        root = [line for line in self.code if "/opt/garmin-ext/own_data.py" in line]
        self.assertEqual(root, ["python -I /opt/garmin-ext/own_data.py </dev/null ||"])
        runs = [line for line in self.code if "/opt/garmin-ext/" in line and line not in root]
        self.assertEqual(len(runs), 4, runs)  # --check-config, worker, enqueue, the server
        for line in runs:
            self.assertRegex(line, r"^(edge_header=\$\()?\(?run_as app python /opt/garmin-ext/\w+\.py\b", line)
        (caddy,) = [line for line in self.code if "caddy run" in line]
        self.assertIn(
            ' EDGE_CLIENT_IP_HEADER="$EDGE_CLIENT_IP_HEADER" setpriv --reuid=caddy --regid=caddy --init-groups'
            " --no-new-privs -- caddy run ",
            caddy,
        )
        self.assertIn(" HOME=/home/caddy ", caddy)
        self.assertTrue(caddy.startswith("exec env -i "), caddy)

    def test_data_is_given_to_app_before_the_check_and_before_each_start(self):
        def first(needle):
            return next(i for i, line in enumerate(self.code) if needle in line)

        self.assertLess(self.code.index("own_data"), first("launch.py --check-config"))
        loop = first("while :")
        start = next(i for i, line in enumerate(self.code) if i > loop and "launch.py </dev/null &" in line)
        self.assertIn("own_data", self.code[loop:start])

    def test_own_data_runs_the_helper_and_a_failure_only_warns(self):
        # The walk itself is tested in test_own_data.py.
        with tempfile.TemporaryDirectory() as tmp:
            stub = os.path.join(tmp, "python")
            with open(stub, "w", encoding="utf-8") as f:
                f.write('#!/bin/sh\necho "ran $*"\nexit 1\n')
            os.chmod(stub, 0o755)
            script = (
                'set -eu\nlog() { echo "entrypoint: $*" >&2; }\n'
                + shell_function(self.text, "own_data")
                + "own_data\necho done\n"
            )
            proc = subprocess.run(
                ["sh", "-c", script],
                env={"PATH": tmp + os.pathsep + "/usr/bin:/bin"},
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=30,
            )
        self.assertEqual((proc.returncode, proc.stdout), (0, "ran -I /opt/garmin-ext/own_data.py\ndone\n"))
        self.assertIn("WARNING: could not give /data to the user app", proc.stderr)

    def test_the_token_folder_is_made_by_app_and_never_through_a_link(self):
        start = self.text.index("# As app, never as root")
        block = self.text[start : self.text.index("has_tokens ||", start)]
        self.assertIn('(run_as app mkdir -p -- "$GARMINTOKENS" </dev/null)', block)
        self.assertIn('(run_as app chmod -- 700 "$GARMINTOKENS" </dev/null)', block)
        with tempfile.TemporaryDirectory() as tmp:
            link = os.path.join(tmp, "tokens")
            os.symlink(tmp, link)
            script = (
                'set -eu\nlog() { echo "entrypoint: $*" >&2; }\ndie() { log "FATAL: $*"; exit 1; }\n'
                'run_as() { shift; exec "$@"; }\nGARMINTOKENS="%s"\n' % link + block + "echo done\n"
            )
            proc = subprocess.run(
                ["sh", "-c", script], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30
            )
            self.assertEqual(proc.returncode, 1, proc.stderr)
            self.assertIn("is a symbolic link", proc.stderr)
            real = os.path.join(tmp, "real", "tokens")
            proc = subprocess.run(
                ["sh", "-c", script.replace(link, real)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual((proc.returncode, proc.stdout), (0, "done\n"), proc.stderr)
            self.assertEqual(os.stat(real).st_mode & 0o777, 0o700)


@unittest.skipUnless(SHELLS, "needs sh on PATH")
class EntrypointBackoff(unittest.TestCase):
    """The supervisor waits longer after each quick exit and stops the container after 8 in a row."""

    def setUp(self):
        text = read(os.path.join(ROOT, "entrypoint.sh"))
        self.block = text[text.index("HEALTHY_RUN=300") : text.index("# $$ is this script's PID")]
        self.assertIn("after_exit() {", self.block)

    def run_exits(self, exits):
        """[(status, seconds run), ...] -> ["delay quick" after each, or "stop"]."""
        calls = "".join('if after_exit %d %d; then echo "$delay $quick"; else echo stop; fi\n' % e for e in exits)
        out = {}
        for shell in SHELLS:
            proc = subprocess.run(
                [shell, "-c", "set -eu\n" + self.block + calls],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            out[shell] = proc.stdout.splitlines()
        self.assertEqual(len(set(map(tuple, out.values()))), 1, out)
        return out[SHELLS[0]]

    def test_quick_exits_double_the_wait_up_to_60_s_then_stop(self):
        self.assertEqual(self.run_exits([(1, 5)] * 8), ["2 1", "4 2", "8 3", "16 4", "32 5", "60 6", "60 7", "stop"])

    def test_a_healthy_run_resets(self):
        self.assertEqual(
            self.run_exits([(1, 5), (1, 5), (1, 5), (1, 300), (1, 5)]), ["2 1", "4 2", "8 3", "2 0", "2 1"]
        )

    def test_sigterm_restarts_at_once_and_counts_nothing(self):
        self.assertEqual(self.run_exits([(1, 5), (143, 5), (1, 5), (143, 900)]), ["2 1", "1 1", "4 2", "1 0"])

    def test_exit_0_is_a_requested_restart_too(self):
        # uvicorn usually exits 0 after the documented manual reload (a SIGTERM): it never stops the container.
        self.assertEqual(self.run_exits([(0, 5)] * 10), ["1 0"] * 10)
        self.assertEqual(self.run_exits([(1, 5), (0, 5), (1, 5)]), ["2 1", "1 1", "4 2"])

    def test_the_supervisor_stops_caddy_with_sigquit(self):
        text = read(os.path.join(ROOT, "entrypoint.sh"))
        self.assertIn("caddy_pid=$$", text)
        self.assertIn('kill -QUIT "$caddy_pid"', text)
        self.assertIn('if ! after_exit "$rc" $(($(date +%s) - started)); then', text)
        self.assertNotIn("sleep 3\n", text)


if __name__ == "__main__":
    unittest.main()
