"""Tests for the Docker Compose path test: scripts/ci-compose.sh, its test-only override
scripts/tests/compose-edge.yaml and edge scripts/tests/compose-edge.Caddyfile, and its CI job.

Standard library only; no Docker. scripts/ci-compose.sh itself runs the stack (CI's
"docker path (compose)" job); these tests keep its files to the rules that make it a fair
stand-in for the Cloudflare tunnel and keep it from touching a real server or leaking a secret.
"""

import os
import re
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SCRIPT = os.path.join(ROOT, "scripts", "ci-compose.sh")
OVERRIDE = os.path.join(HERE, "compose-edge.yaml")
EDGE = os.path.join(HERE, "compose-edge.Caddyfile")
COMPOSE = os.path.join(ROOT, "compose.yaml")
DOCKERFILE = os.path.join(ROOT, "Dockerfile")
WORKFLOW = os.path.join(ROOT, ".github", "workflows", "ci.yml")
SECRETS = ("OWNER_SECRET", "MCP_BEARER_TOKEN", "GARMIN_PERSONAL_API_KEY")


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def code_lines(text):
    """The lines of a YAML or shell file without comments and blank lines."""
    out = []
    for line in text.splitlines():
        if line.lstrip().startswith("#") or not line.strip():
            continue
        out.append(line)
    return out


def blocks(text, indent):
    """{key: its lines} for the keys at exactly `indent` spaces, each with the more indented lines under it."""
    found, key = {}, None
    for line in code_lines(text):
        depth = len(line) - len(line.lstrip(" "))
        if depth == indent and line.rstrip().endswith(":"):
            key = line.strip()[:-1]
            found[key] = []
        elif depth <= indent:
            key = None
        elif key is not None:
            found[key].append(line)
    return found


def section(text, name):
    """The lines under a top-level key (services:, networks:)."""
    return "\n".join(blocks(text, 0).get(name, []))


class Override(unittest.TestCase):
    def setUp(self):
        self.text = read(OVERRIDE)
        self.services = blocks(section(self.text, "services"), 2)

    def test_only_the_edge_publishes_a_port_and_only_on_loopback(self):
        self.assertEqual(set(self.services), {"app", "tunnel", "edge"})
        for name in ("app", "tunnel"):
            with self.subTest(service=name):
                self.assertNotIn("ports:", "\n".join(self.services[name]))
        edge = "\n".join(self.services["edge"])
        ports = re.findall(r"^\s+- (.+)$", edge.split("ports:", 1)[1].split("networks:", 1)[0], re.M)
        self.assertEqual(ports, ["127.0.0.1:${CI_EDGE_PORT:?set by scripts/ci-compose.sh}:8080"])

    def test_the_app_joins_only_the_internal_network(self):
        self.assertIn("    networks: [inside]", self.services["app"])
        networks = blocks(section(self.text, "networks"), 2)
        self.assertEqual(networks["inside"], ["    internal: true"])
        self.assertIn("    networks: [inside, outside]", self.services["edge"])

    def test_the_settings_files_are_the_tests_own(self):
        # !override: compose.yaml's env_file (.env, tunnel.env in the repository) is replaced, not added to.
        for name, var in (("app", "CI_COMPOSE_ENV"), ("tunnel", "CI_COMPOSE_TUNNEL_ENV")):
            with self.subTest(service=name):
                body = "\n".join(self.services[name])
                self.assertIn("env_file: !override", body)
                self.assertIn("${" + var + ":?", body)
        self.assertIn("    profiles: [real-tunnel]", self.services["tunnel"])

    def test_the_edge_waits_for_a_healthy_app_like_the_tunnel(self):
        edge = "\n".join(self.services["edge"])
        self.assertRegex(edge, r"depends_on:\n\s+app:\n\s+condition: service_healthy")
        self.assertIn("no-new-privileges:true", edge)

    def test_compose_yaml_itself_still_publishes_no_port(self):
        self.assertNotIn("ports:", "\n".join(code_lines(read(COMPOSE))))


class Edge(unittest.TestCase):
    def test_the_edge_names_the_caller_like_cloudflare(self):
        lines = [line.strip() for line in code_lines(read(EDGE))]
        self.assertIn("reverse_proxy app:8080 {", lines)  # the tunnel's route (docs/deploy-docker.md)
        self.assertIn("header_up CF-Connecting-IP {remote_host}", lines)
        # The app's header (compose.yaml) is the one the edge sets.
        self.assertIn("EDGE_CLIENT_IP_HEADER: CF-Connecting-IP", read(COMPOSE))


class Script(unittest.TestCase):
    def setUp(self):
        self.text = read(SCRIPT)

    def test_the_edge_image_is_the_dockerfiles_caddy(self):
        expr = re.search(r"EDGE_IMAGE=\$\(sed -n '([^']+)' Dockerfile\)", self.text).group(1)
        out = subprocess.run(["sed", "-n", expr, DOCKERFILE], capture_output=True, text=True, check=True).stdout
        want = re.findall(r"^FROM (caddy:\S+@sha256:[0-9a-f]{64}) AS caddy$", read(DOCKERFILE), re.M)
        self.assertEqual(len(want), 1)
        self.assertEqual(out.splitlines(), want)

    def test_the_real_compose_yaml_is_used_with_a_project_of_its_own(self):
        self.assertIn('-f compose.yaml -f "$OVERRIDE"', self.text)
        self.assertIn('--env-file "$WORK/compose-vars.env"', self.text)  # never the repository's .env
        self.assertIn('-p "$CP"', self.text)
        self.assertIn("trap cleanup EXIT", self.text)
        self.assertIn("down --volumes --rmi local", self.text)

    def test_no_secret_is_printed(self):
        allowed = (
            re.compile(
                r'^\s*(OWNER_SECRET|MCP_BEARER_TOKEN|GARMIN_PERSONAL_API_KEY)=("fk!)?\$\(openssl rand -hex \d+\)"?$'
            ),
            re.compile(r'^\s*echo "::add-mask::\$(OWNER_SECRET|MCP_BEARER_TOKEN|GARMIN_PERSONAL_API_KEY)"$'),
            re.compile(r'^\s*printf .*"\$OWNER_SECRET" "\$MCP_BEARER_TOKEN"$'),
            re.compile(r"""^\s*if \[ "\$1" = key \]; then printf .* "\$GARMIN_PERSONAL_API_KEY"; fi$"""),
            re.compile(
                r'^\s*log_hits\(\) \{ grep -cF -e "\$OWNER_SECRET" -e "\$MCP_BEARER_TOKEN" '
                r'-e "\$GARMIN_PERSONAL_API_KEY" "\$1" \|\| true; \}$'
            ),
            re.compile(
                r'^\s*grep -cF -e "\$OWNER_SECRET" -e "\$MCP_BEARER_TOKEN" -e "\$POSTGRES_PASSWORD" '
                r'-e "\$HISTORY_TOKEN_KEY" "\$1" \|\| true$'
            ),
        )
        for line in code_lines(self.text):
            if not any("$" + name in line or "${" + name in line for name in SECRETS):
                continue
            with self.subTest(line=line.strip()):
                self.assertTrue(any(p.match(line) for p in allowed), "a secret value is used here")
        # Both printf lines write into the test's .env (mode 600 by umask), never to the output.
        self.assertRegex(self.text, r'umask 077\n\s+\{\n(.*\n){7}\s+\} >"\$WORK/app\.env"')

    def test_leg_4_uses_the_real_domain_files_and_a_local_ca(self):
        self.assertIn('-f compose.yaml -f compose.caddy.yaml -f "$DOMAIN_OVERRIDE"', self.text)
        self.assertIn("DOMAIN_OVERRIDE=scripts/tests/compose-domain.yaml", self.text)
        # A .localhost name: it resolves to this machine, and no public CA signs it.
        self.assertRegex(self.text, r"(?m)^DOMAIN_HOST=[a-z0-9.-]+\.localhost$")
        # The test Caddyfile is the real one plus local_certs, read from config/edge.Caddyfile.
        self.assertIn('config/edge.Caddyfile >"$WORK/edge.Caddyfile"', self.text)
        self.assertIn('print "\\tlocal_certs"', self.text)
        # Every HTTPS request checks the certificate against Caddy's local root: no -k / --insecure.
        self.assertIn('--resolve "$DOMAIN_HOST:$PORT:127.0.0.1" --cacert "$WORK/root.crt"', self.text)
        self.assertIn('SSL_CERT_FILE="$WORK/root.crt"', self.text)
        for insecure in (" -k ", "--insecure", "verify=False"):
            self.assertNotIn(insecure, self.text)
        # The domain lines setup.sh writes reach the app, whose config check must pass with them.
        self.assertIn("COMPOSE_FILE=compose.yaml:compose.caddy.yaml", self.text)
        self.assertIn("dd down --volumes --rmi local --remove-orphans", self.text)

    def test_leg_4_checks_the_edge_log_with_the_app_down(self):
        # config/edge.Caddyfile's error route: with app stopped, the edge's 502 carries no banner and its
        # log holds neither the planted query string nor the planted header.
        step = self.text[self.text.index("dd stop --timeout 10 app") : self.text.index("check domain/edge-app-down")]
        self.assertIn('"$HTTPS_BASE/consent?req=$planted-query"', step)
        self.assertIn('-H "X-Api-Key: $planted-header"', step)
        self.assertIn('dd logs --no-color --no-log-prefix edge >"$WORK/edge-down.log"', step)
        self.assertIn('[ "$code" = 502 ] && [ "$hits" = 0 ] && [ "$banners" = 0 ] && ok=yes', step)
        # Before the clean-up, so the edge is still running.
        self.assertLess(self.text.index("check domain/edge-app-down"), self.text.index("# --- 5. clean up"))

    def test_the_test_caddyfile_only_adds_lines(self):
        expr = re.search(r"awk '(.*?)' config/edge\.Caddyfile", self.text, re.S).group(1)
        out = subprocess.run(
            ["awk", expr, os.path.join(ROOT, "config", "edge.Caddyfile")], capture_output=True, text=True, check=True
        ).stdout.splitlines()
        real = read(os.path.join(ROOT, "config", "edge.Caddyfile")).splitlines()
        added = list(out)
        for line in real:
            added.remove(line)
        self.assertEqual(added, ["\tlocal_certs", "\tskip_install_trust", "\theader X-CI-Edge-Client-IP {remote_host}"])
        self.assertEqual(out[out.index("{") + 1], "\tlocal_certs")
        self.assertEqual(out[out.index("{$DOMAIN} {") + 1], "\theader X-CI-Edge-Client-IP {remote_host}")


class DomainOverride(unittest.TestCase):
    """scripts/tests/compose-domain.yaml: the test's changes to HTTPS choice 2, and nothing else."""

    def setUp(self):
        self.text = read(os.path.join(HERE, "compose-domain.yaml"))
        self.services = blocks(section(self.text, "services"), 2)

    def test_only_the_edge_publishes_and_only_443_on_loopback(self):
        self.assertEqual(set(self.services), {"app", "edge", "edge-config"})
        self.assertNotIn("ports:", "\n".join(self.services["edge-config"]))
        self.assertNotIn("ports:", "\n".join(self.services["app"]))
        edge = "\n".join(self.services["edge"])
        self.assertIn("ports: !override", edge)  # compose.caddy.yaml's 80 and 443 on every address are dropped
        self.assertEqual(
            re.findall(r"^\s+- (.+:443)$", edge, re.M), ["127.0.0.1:${CI_EDGE_PORT:?set by scripts/ci-compose.sh}:443"]
        )

    def test_leg_4_runs_the_edge_with_the_real_capabilities(self):
        # The override leaves compose.caddy.yaml's cap_drop and cap_add alone, and leg 4 checks them as Docker
        # runs the edge: the certificate and ports 80/443 work with NET_BIND_SERVICE only.
        edge = "\n".join(self.services["edge"])
        self.assertNotIn("cap_", edge)
        caddy = [line.strip() for line in code_lines(read(os.path.join(ROOT, "compose.caddy.yaml")))]
        self.assertIn("cap_drop: [ALL]", caddy)
        self.assertIn("cap_add: [NET_BIND_SERVICE]", caddy)
        self.assertIn(
            """check domain/edge-caps "$(yes_if test "$got" = '["ALL"]|["NET_BIND_SERVICE"]')\"""", read(SCRIPT)
        )

    def test_the_app_is_cut_off_and_reads_the_tests_settings(self):
        app = "\n".join(self.services["app"])
        self.assertIn("env_file: !override", app)
        self.assertIn("networks: [inside]", app)
        self.assertEqual(blocks(section(self.text, "networks"), 2)["inside"], ["    internal: true"])

    def test_the_caddyfile_replaces_the_real_one_at_the_same_target(self):
        copier = "\n".join(self.services["edge-config"])
        self.assertIn("- ${CI_EDGE_CADDYFILE:?set by scripts/ci-compose.sh}:/source/Caddyfile:ro", copier)
        caddy = read(os.path.join(ROOT, "compose.caddy.yaml"))
        self.assertIn("- ./config/edge.Caddyfile:/source/Caddyfile:ro", caddy)
        self.assertIn("- edge-config:/etc/caddy-edge:ro", caddy)
        # edge-config keeps its image, command, capabilities and network; the edge its image, environment and
        # volumes: the override names none of them.
        for key in ("image:", "command:", "cap_", "network_mode", "edge-config:/"):
            self.assertNotIn(key, copier)
        edge = "\n".join(self.services["edge"])
        for key in ("image:", "environment:", "env_file:", "volumes:", "edge-certs", "Caddyfile"):
            self.assertNotIn(key, edge)

    def test_leg_4_proves_a_restrictive_umask_and_port_80(self):
        # R-1: the test Caddyfile is mode 600 and the test user's, as umask 077 leaves a clone's; the edge comes up
        # only through edge-config's 0444 copy, which leg 4 checks with edge-config's settings. N-7: port 80's
        # redirect carries no banner.
        text = read(SCRIPT)
        self.assertLess(text.index('chmod 600 "$WORK/edge.Caddyfile"'), text.index("dd up -d --no-build"))
        for line in (
            """want='exited 0|["ALL"]|["DAC_OVERRIDE"]|none|true|["no-new-privileges:true"]'""",
            'check domain/edge-config-copy "$(yes_if test "$src|$copy" = "600|444 0")"',
            'want="volume:${CP}_edge-certs:/data:true volume:${CP}_edge-config:/etc/caddy-edge:false"',
            'want="308|https://$DOMAIN_HOST/ci-port80?x=1|0"',
        ):
            self.assertIn(line, text)


class HistoryLeg(unittest.TestCase):
    """Leg 5: compose.history.yaml in a project of its own, with scripts/tests/compose-history.yaml."""

    def setUp(self):
        self.text = read(SCRIPT)
        self.override = read(os.path.join(HERE, "compose-history.yaml"))
        self.services = blocks(section(self.override, "services"), 2)

    def test_the_override_only_cuts_app_and_worker_off(self):
        self.assertEqual(set(self.services), {"app", "worker"})
        self.assertEqual(self.services["app"], ["    networks: !override [inside, history]"])
        self.assertEqual(self.services["worker"], ["    networks: !override [history]"])
        # db and scheduler run exactly as compose.history.yaml has them.
        self.assertNotIn("ports:", self.override)

    def test_the_leg_uses_the_real_files_and_its_own_project(self):
        self.assertIn('-f compose.yaml -f "$OVERRIDE" -f compose.history.yaml -f "$HISTORY_OVERRIDE"', self.text)
        self.assertIn('CPH="$CP-history"', self.text)
        self.assertIn('-p "$CPH"', self.text)
        self.assertIn('--env-file "$WORK/history-vars.env"', self.text)
        self.assertIn("dh down --volumes --rmi local --remove-orphans", self.text)
        # The cleanup on exit takes leg 5's project down too.
        cleanup = self.text.split("cleanup() {", 1)[1].split("\n}", 1)[0]
        self.assertIn("dh down --volumes --rmi local", cleanup)

    def test_the_leg_checks_what_the_task_needs(self):
        for name in (
            "history/build",
            "history/readyz",
            "history/signin",
            "history/db-network",
            "history/worker",
            "history/scheduler-start",
            "history/scheduler-forced",
            "history/keeps-data",
            "history/log-secrets",
            "history/caddy-env",
            "history/service-env",
            "history/down",
        ):
            with self.subTest(check=name):
                self.assertIn(name, self.text)
        self.assertIn("history/$s-no-port", self.text)
        self.assertIn("dh exec -T scheduler /entrypoint.sh", self.text)
        # The tool list Claude sees names history search's and the plan's tools.
        self.assertIn("find_similar_weeks search_history plan_assess plan_get plan_preview", self.text)

    def test_caddy_env_reads_the_names_entrypoint_keeps(self):
        """history/caddy-env cuts the app's environment to the names of entrypoint.sh's `exec env -i` line. When it
        read `-u NAME` words that line no longer had, grep found none and set -e ended the script there."""
        (line,) = [x for x in self.text.splitlines() if x.startswith("kept_names=$(")]
        out = subprocess.run(
            ["bash", "-c", "set -euo pipefail; " + line + '; printf %s "$kept_names"'],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        names = set(out.split("|"))
        self.assertLessEqual({"PORT", "GARMIN_MCP_PORT", "EDGE_CLIENT_IP_HEADER"}, names)
        self.assertFalse(names & {*SECRETS, "POSTGRES_PASSWORD", "PGPASSWORD", "DATABASE_URL", "HISTORY_TOKEN_KEY"})


class HistoryCompose(unittest.TestCase):
    """compose.history.yaml itself: what only a reading of the file can show."""

    def setUp(self):
        self.text = read(os.path.join(ROOT, "compose.history.yaml"))
        self.services = blocks(section(self.text, "services"), 2)

    def test_services_and_no_published_port(self):
        self.assertEqual(set(self.services), {"app", "db", "worker", "scheduler"})
        self.assertNotIn("ports:", "\n".join(code_lines(self.text)))
        self.assertNotIn("env_file", "\n".join(code_lines(self.text)))

    def test_the_scheduler_loop(self):
        body = "\n".join(self.services["scheduler"])
        self.assertIn("if /entrypoint.sh; then s=86400; touch ", body)
        self.assertIn("; else s=900; rm -f ", body)
        self.assertIn("trap 'exit 0' TERM INT;", body)
        self.assertIn('sleep "$${s}" & wait "$$!";', body)
        self.assertIn("ROLE: enqueue", body)
        self.assertIn("networks: [history]", body)

    def test_the_scheduler_is_healthy_only_while_its_last_run_ended_well(self):
        """The file's own loop in a real shell; the stand-in for the image's entrypoint ends with each code in turn,
        then stops the loop, and sleep waits for nothing."""
        body = "\n".join(self.services["scheduler"])
        self.assertIn('test: ["CMD", "test", "-f", "/tmp/last-run-ok"]', body)
        loop = " ".join(body[body.index("trap 'exit 0'") : body.index("    environment:")].split()).replace("$$", "$")
        for codes, healthy in (("", False), ("1", False), ("0", True), ("1 0", True), ("0 1", False)):
            with self.subTest(codes=codes), tempfile.TemporaryDirectory() as tmp:
                flag, entry = os.path.join(tmp, "last-run-ok"), os.path.join(tmp, "entry.sh")
                files = {
                    flag: "",  # from the container's life before a restart
                    os.path.join(tmp, "codes"): "".join(f"{c}\n" for c in codes.split()),
                    os.path.join(tmp, "sleep"): "#!/bin/sh\n",
                    entry: f'#!/bin/sh\ncd "{tmp}"\nc=$(sed -n 1p codes)\n[ -n "$c" ] || kill -TERM "$PPID"\n'
                    'sed 1d codes >rest && mv rest codes\nexit "${c:-3}"\n',
                }
                for path, text in files.items():
                    with open(path, "w", encoding="utf-8") as fh:
                        fh.write(text)
                    os.chmod(path, 0o700)
                script = loop.replace("/entrypoint.sh", entry).replace("/tmp/last-run-ok", flag)
                env = {"PATH": tmp + os.pathsep + os.environ["PATH"]}
                run = subprocess.run(["/bin/sh", "-c", script], env=env, capture_output=True, text=True, timeout=30)
                self.assertEqual((run.returncode, os.path.exists(flag)), (0, healthy), run.stderr)
                waits = re.findall(r"next run in (\d+) s", run.stderr)
                self.assertEqual(waits, ["86400" if c == "0" else "900" for c in codes.split()])

    def test_the_internal_network(self):
        self.assertEqual(blocks(section(self.text, "networks"), 2)["history"], ["    internal: true"])


class UpgradeLeg(unittest.TestCase):
    """Leg 7: the previous release's compose setup with its published image, then this checkout's files."""

    def setUp(self):
        self.script = read(SCRIPT)
        self.leg = self.script[self.script.index("# --- 7. upgrade") :]

    def test_the_old_release_runs_its_own_files_and_its_published_image(self):
        self.assertIn('git archive "v$PREV" compose.yaml', self.leg)
        # A release with no published image (1.2.5) is passed over for the one before it.
        self.assertIn(
            'grep -q "^ghcr\\.io/ivgenich/coach-mcp-for-garmin:$v@sha256:" config/image-digests.txt', self.leg
        )
        self.assertIn('-f "$WORK/prev/compose.yaml" -f "$WORK/prev/$OVERRIDE" "$@"; }', self.leg)
        self.assertNotIn("build", self.leg[self.leg.index("du_old()") : self.leg.index("uid_app()")])
        self.assertIn('[ "$got" = "$prev_image" ] || ok=no', self.leg)

    def test_this_checkout_takes_the_same_project_over(self):
        self.assertIn(
            'du_new() { docker compose -p "$CPU" --project-directory "$ROOT" --env-file '
            '"$WORK/compose-vars.env" \\\n\t-f compose.yaml -f "$OVERRIDE" -f compose.build.yaml "$@"; }',
            self.script,
        )
        self.assertIn('du_old() { docker compose -p "$CPU" --project-directory "$WORK/prev"', self.leg)
        self.assertEqual(self.script.count('-p "$CPU"'), 2)  # old and new: one project, one volume
        self.assertIn("du_new down --volumes --rmi local --remove-orphans --timeout 5", self.script)  # cleanup()
        for name in ("old-up", "new-up", "signins", "files", "log-secrets", "down"):
            with self.subTest(check=name):
                self.assertIn(f"check upgrade/{name} ", self.leg)
        self.assertIn("signin upgrade config/enabled-tools.txt", self.leg)

    def test_a_release_without_a_published_image_is_skipped_aloud_and_ci_requires_a_tag(self):
        self.assertIn('upgrade_skip="v$PREV published no image (it built from its checkout)"', self.leg)
        self.assertIn('echo "SKIP  upgrade: $upgrade_skip"', self.leg)
        self.assertIn(
            '[ "${COMPOSE_TEST_UPGRADE:-}" != require ] || check upgrade/previous no "$upgrade_skip"', self.leg
        )
        job = "\n".join(blocks(section(read(WORKFLOW), "jobs"), 2)["compose"])
        self.assertIn("COMPOSE_TEST_UPGRADE: require", job)

    def test_an_image_that_was_here_before_stays(self):
        self.assertIn('[ "$prev_here" = yes ] || docker image rm "$prev_image"', self.leg)


class Workflow(unittest.TestCase):
    def setUp(self):
        self.text = read(WORKFLOW)
        self.job = "\n".join(blocks(section(self.text, "jobs"), 2)["compose"])

    def test_the_job_runs_the_script_on_amd64_and_arm64(self):
        self.assertIn("name: docker path (compose)${{ matrix.label }}", self.job)
        self.assertIn("run: scripts/ci-compose.sh", self.job)
        self.assertEqual(re.findall(r"- runner: (\S+)", self.job), ["ubuntu-24.04", "ubuntu-24.04-arm"])
        self.assertIn("timeout-minutes:", self.job)
        self.assertIn("persist-credentials: false", self.job)

    def test_every_action_is_pinned_by_sha_and_nothing_is_published(self):
        for use in re.findall(r"uses: (\S+)", self.job):
            with self.subTest(uses=use):
                self.assertRegex(use, r"^[\w.-]+/[\w.-]+@[0-9a-f]{40}$")
        # The one registry name allowed: grype's anonymous read of the published images (the Monday scan).
        reads = '"registry:ghcr.io/ivgenich/$name:latest"'
        self.assertEqual(self.text.count(reads), 1)
        for banned in ("docker push", "ghcr.io", "packages: write", "docker/login-action"):
            with self.subTest(banned=banned):
                self.assertNotIn(banned, self.text.replace(reads, ""))
        self.assertRegex(self.text, r"(?m)^permissions:\n  contents: read$")


class TestLegTimeLimits(unittest.TestCase):
    """The test legs' time limits. Each leg runs scripts/ci-unittest.py, which kills a worker whose module
    hangs and names the module; a job limit hit first would fail CI with no test result at all. So every
    limit is above the script's own, and has room for a slow runner over the time its comment expects."""

    LEGS = ("tests-stdlib", "tests-full", "tests-postgres")

    def setUp(self):
        self.text = read(WORKFLOW)
        self.jobs = blocks(section(self.text, "jobs"), 2)

    def limit(self, leg):
        (limit,) = [int(m.group(1)) for m in map(re.compile(r"^\s*timeout-minutes: (\d+)$").match, self.jobs[leg]) if m]
        return limit

    def comment(self, leg):
        start = self.text.index(f"\n  {leg}:\n")
        return self.text[start : self.text.index("timeout-minutes:", start)]

    def module_timeout(self, leg):
        """The seconds after which the leg's run kills a hanging module: its --module-timeout, or the
        script's default."""
        script = read(os.path.join(ROOT, "scripts", "ci-unittest.py"))
        (default,) = re.findall(r"(?m)^MODULE_TIMEOUT = (\d+)\.0$", script)
        given = re.findall(r"--module-timeout (\d+)\b", "\n".join(self.jobs[leg]))
        self.assertLessEqual(len(given), 1)
        return int(given[0]) if given else int(default)

    def test_each_limit_is_above_the_scripts_own_module_timeout(self):
        for leg in self.LEGS:
            with self.subTest(leg=leg):
                seconds = self.module_timeout(leg)
                self.assertGreaterEqual(self.limit(leg) * 60, seconds + 240)
                self.assertIn(f"over {seconds // 60} minutes", self.comment(leg))

    def test_a_hang_in_the_last_module_still_ends_before_the_job_limit(self):
        # The run kills a hanging module only after its timeout: a module that hangs at the end of the
        # expected time (taken at 1.5x for a slow runner) must still be named a minute before the job is
        # cancelled. With the default 10 minutes the 15-minute stdlib job was cancelled first.
        for leg in self.LEGS:
            with self.subTest(leg=leg):
                (expected,) = re.findall(r"[Ee]xpected(?: now)?: about (\d+) minutes", self.comment(leg))
                self.assertLessEqual(int(expected) * 90 + self.module_timeout(leg) + 60, self.limit(leg) * 60)

    def test_each_limit_is_at_least_twice_the_time_its_comment_expects(self):
        for leg in self.LEGS:
            with self.subTest(leg=leg):
                (expected,) = re.findall(r"[Ee]xpected(?: now)?: about (\d+) minutes", self.comment(leg))
                self.assertGreaterEqual(self.limit(leg), 2 * int(expected), self.comment(leg))

    def test_each_leg_runs_the_script_with_one_worker_per_cpu(self):
        # No --jobs: the script's default is the CPU count. --jobs 1 would bring the 34-minute leg back.
        for leg in self.LEGS:
            with self.subTest(leg=leg):
                body = "\n".join(self.jobs[leg])
                self.assertEqual(body.count("scripts/ci-unittest.py"), 1)
                self.assertNotIn("--jobs", body)
                self.assertNotIn("--shard", body)  # no matrix: one job runs every module

    def test_the_full_leg_still_measures_coverage_and_checks_the_floor(self):
        body = "\n".join(self.jobs["tests-full"])
        self.assertIn("python -B -m coverage run --rcfile=pyproject.toml scripts/ci-unittest.py", body)
        self.assertLess(body.index("coverage run"), body.index("coverage combine --rcfile=pyproject.toml"))
        self.assertLess(body.index("coverage combine"), body.index("coverage report --rcfile=pyproject.toml"))
        self.assertIn('REQUIRE_UPSTREAM: "1"', body)
        self.assertFalse(os.path.exists(os.path.join(ROOT, ".coveragerc")))  # one place for the settings
        rc = read(os.path.join(ROOT, "pyproject.toml"))
        self.assertRegex(rc, r"(?m)^\[tool\.coverage\.run\]$")
        self.assertRegex(rc, r"(?m)^parallel = true$")  # one data file per worker process
        self.assertRegex(rc, r'(?m)^patch = \["subprocess"\]$')  # the workers are child processes (a list in TOML)
        self.assertRegex(rc, r"(?m)^fail_under = \d+$")


if __name__ == "__main__":
    unittest.main()
