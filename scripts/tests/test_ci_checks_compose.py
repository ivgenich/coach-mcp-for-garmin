"""Tests for scripts/ci-checks.py compose: the compose files' rules, and Dependabot's compose entry."""

from __future__ import annotations

import os
import re
import sys
import unittest

# The support module sits beside this file: found also when the file is run by path (ci-local.sh --changed).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_ci_checks_support import (
    CADDY,
    IMAGE,
    ROOT,
    load,
)


def resolved_services(mode):
    """What `docker compose config` resolves for the stub settings, in the shape compose_problems reads."""
    app = {
        "environment": {"GARMIN_AUTH": "full", "PORT": "8080", "EDGE_CLIENT_IP_HEADER": "CF-Connecting-IP"},
        "cap_drop": ["ALL"],
        "cap_add": ["CHOWN", "DAC_OVERRIDE", "FOWNER", "KILL", "NET_BIND_SERVICE", "SETGID", "SETUID"],
        "volumes": [{"type": "volume", "source": "coach-data", "target": "/data"}],
    }
    if mode == "tunnel":
        return {
            "app": app,
            "tunnel": {"environment": {"TUNNEL_TOKEN": "ci-placeholder"}, "cap_drop": ["ALL"], "read_only": True},
        }
    edge = {
        "image": CADDY,
        "restart": "unless-stopped",
        "security_opt": ["no-new-privileges:true"],
        "cap_drop": ["ALL"],
        "cap_add": ["NET_BIND_SERVICE"],
        "command": ["caddy", "run", "--config", "/etc/caddy-edge/Caddyfile", "--adapter", "caddyfile"],
        "depends_on": {
            "app": {"condition": "service_healthy", "required": True},
            "edge-config": {"condition": "service_completed_successfully", "required": True},
        },
        "environment": {"DOMAIN": "coach.example.com", "ACME_EMAIL": "ci@example.com"},
        "logging": {"driver": "json-file", "options": {"max-size": "10m", "max-file": "3"}},
        "volumes": [
            {"type": "volume", "source": "edge-config", "target": "/etc/caddy-edge", "read_only": True},
            {"type": "volume", "source": "edge-certs", "target": "/data"},
        ],
        "ports": [
            {"mode": "ingress", "target": 80, "published": "80", "protocol": "tcp"},
            {"mode": "ingress", "target": 443, "published": "443", "protocol": "tcp"},
            {"mode": "ingress", "target": 443, "published": "443", "protocol": "udp"},
        ],
    }
    copier = {
        "image": CADDY,
        "restart": "no",
        "network_mode": "none",
        "read_only": True,
        "security_opt": ["no-new-privileges:true"],
        "cap_drop": ["ALL"],
        "cap_add": ["DAC_OVERRIDE"],
        "logging": {"driver": "json-file", "options": {"max-size": "1m", "max-file": "1"}},
        "volumes": [
            {"type": "bind", "source": "/x/config/edge.Caddyfile", "target": "/source/Caddyfile", "read_only": True},
            {"type": "volume", "source": "edge-config", "target": "/edge-config"},
        ],
    }
    return {"app": app, "edge": edge, "edge-config": copier}


class ComposeRules(unittest.TestCase):
    """compose_problems: the tunnel mode publishes nothing; the domain mode publishes 80 and 443 on the edge only."""

    def setUp(self):
        self.cc = load()

    def problems(self, services, mode):
        return self.cc.compose_problems(services, mode, CADDY if mode == "domain" else None)

    def test_the_good_shapes_pass(self):
        self.assertEqual(self.problems(resolved_services("tunnel"), "tunnel"), [])
        self.assertEqual(self.problems(resolved_services("domain"), "domain"), [])
        domain = resolved_services("domain")
        domain["edge"]["ports"] = domain["edge"]["ports"][:2]  # 443/udp is optional
        self.assertEqual(self.problems(domain, "domain"), [])

    def test_no_port_on_app_or_tunnel_in_either_mode(self):
        port = [{"mode": "ingress", "target": 8080, "published": "8080", "protocol": "tcp"}]
        for mode, name in (("tunnel", "app"), ("tunnel", "tunnel"), ("domain", "app")):
            with self.subTest(mode=mode, service=name):
                services = resolved_services(mode)
                services[name]["ports"] = port
                problems = self.problems(services, mode)
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(f"{name}: publishes a port", problems[0])

    def test_app_and_tunnel_keep_only_their_capabilities(self):
        cases = (
            ("tunnel", "app", "cap_drop", None),
            ("tunnel", "app", "cap_drop", ["NET_RAW"]),
            ("tunnel", "app", "cap_add", ["CHOWN", "SETGID", "SETUID"]),
            (
                "domain",
                "app",
                "cap_add",
                ["CHOWN", "DAC_OVERRIDE", "FOWNER", "KILL", "NET_BIND_SERVICE", "SETGID", "SETUID", "NET_RAW"],
            ),
            ("tunnel", "tunnel", "cap_drop", []),
            ("tunnel", "tunnel", "cap_add", ["NET_RAW"]),
        )
        for mode, name, key, value in cases:
            with self.subTest(mode=mode, service=name, key=key, value=value):
                services = resolved_services(mode)
                services[name][key] = value
                problems = self.problems(services, mode)
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(f"{name}: must drop every capability but", problems[0])
        services = resolved_services("tunnel")
        services["tunnel"]["read_only"] = False
        problems = self.problems(services, "tunnel")
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("tunnel: its file system is not read-only", problems[0])

    def test_the_edge_publishes_exactly_80_and_443(self):
        bad = (
            [{"target": 443, "published": "443", "protocol": "tcp"}],  # no 80: no certificate check
            [
                {"target": 80, "published": "80", "protocol": "tcp"},
                {"target": 443, "published": "443", "protocol": "tcp"},
                {"target": 2019, "published": "2019", "protocol": "tcp"},
            ],  # an extra port
            [
                {"target": 80, "published": "8080", "protocol": "tcp"},
                {"target": 443, "published": "443", "protocol": "tcp"},
            ],
            [
                {"target": 80, "published": "80", "protocol": "tcp", "host_ip": "127.0.0.1"},
                {"target": 443, "published": "443", "protocol": "tcp"},
            ],  # the test override's shape, not a server's
            [],
        )
        for ports in bad:
            with self.subTest(ports=ports):
                services = resolved_services("domain")
                services["edge"]["ports"] = ports
                problems = self.problems(services, "domain")
                self.assertEqual(len(problems), 1, problems)
                self.assertIn("edge: publishes", problems[0])

    def test_the_edge_gets_no_setting_of_the_app(self):
        services = resolved_services("domain")
        services["edge"]["environment"].update({"OWNER_SECRET": "x", "GARMIN_AUTH": "full"})
        problems = self.problems(services, "domain")
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("edge: gets GARMIN_AUTH, OWNER_SECRET; only DOMAIN and ACME_EMAIL", problems[0])

    def test_the_edge_settings(self):
        cases = (
            ("image", "caddy:2.11.8@sha256:" + "c" * 64, "is not the Dockerfile's"),
            ("restart", "always", "restart is 'always'"),
            ("security_opt", [], "no-new-privileges"),
            ("cap_drop", None, "capabilities"),
            ("cap_drop", ["NET_RAW"], "capabilities"),
            ("cap_add", ["NET_BIND_SERVICE", "NET_RAW"], "capabilities"),
            ("logging", {"driver": "local"}, "logs are not rotated"),
            (
                "volumes",
                [
                    {"type": "volume", "source": "edge-config", "target": "/etc/caddy-edge", "read_only": True},
                    {"type": "volume", "source": "coach-data", "target": "/data"},
                ],
                "coach-data",
            ),
            (
                "volumes",
                [
                    {"type": "volume", "source": "edge-config", "target": "/etc/caddy-edge", "read_only": True},
                    {"type": "volume", "source": "certs", "target": "/srv"},
                ],
                "volume of its own",
            ),
            ("network_mode", "host", "network_mode"),
            # R-1: the config comes from edge-config, never a host file the edge (no DAC_OVERRIDE) may not read
            (
                "volumes",
                [
                    {"type": "bind", "source": "/x/config/edge.Caddyfile", "target": "/etc/caddy/Caddyfile"},
                    {"type": "volume", "source": "edge-certs", "target": "/data"},
                    {"type": "volume", "source": "edge-config", "target": "/etc/caddy-edge", "read_only": True},
                ],
                "bind-mounts a host file",
            ),
            (
                "volumes",
                [
                    {"type": "volume", "source": "edge-config", "target": "/etc/caddy-edge"},
                    {"type": "volume", "source": "edge-certs", "target": "/data"},
                ],
                "not mounted read-only",
            ),
            ("command", ["caddy", "run", "--config", "/etc/caddy/Caddyfile"], "/etc/caddy-edge/Caddyfile"),
            ("depends_on", {"app": {"condition": "service_healthy"}}, "wait for edge-config"),
        )
        for key, value, want in cases:
            with self.subTest(key=key, value=value):
                services = resolved_services("domain")
                services["edge"][key] = value
                problems = self.problems(services, "domain")
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(want, problems[0])

    def test_the_edge_config_copy_settings(self):
        cases = (
            ("image", "caddy:2.11.8@sha256:" + "c" * 64, "edge-config: image"),
            ("restart", "unless-stopped", "runs once per up"),
            ("network_mode", None, "network_mode is None"),
            ("read_only", False, "not read-only"),
            ("security_opt", [], "no-new-privileges"),
            ("cap_add", ["DAC_OVERRIDE", "DAC_READ_SEARCH"], "DAC_OVERRIDE only"),
            ("cap_drop", [], "DAC_OVERRIDE only"),
            ("environment", {"DOMAIN": "x"}, "gets DOMAIN"),
            ("logging", {}, "logs are not rotated"),
            ("ports", [{"target": 80, "published": "80"}], "publishes a port"),
            (
                "volumes",
                [
                    {"type": "bind", "source": "/x/config/edge.Caddyfile", "target": "/source/Caddyfile"},
                    {"type": "volume", "source": "edge-config", "target": "/edge-config"},
                ],
                "mounts",
            ),
            (
                "volumes",
                [
                    {
                        "type": "bind",
                        "source": "/x/config/edge.Caddyfile",
                        "target": "/source/Caddyfile",
                        "read_only": True,
                    },
                    {"type": "volume", "source": "edge-config", "target": "/edge-config"},
                    {"type": "bind", "source": "/", "target": "/host"},
                ],
                "mounts",
            ),
        )
        for key, value, want in cases:
            with self.subTest(key=key, value=value):
                services = resolved_services("domain")
                services["edge-config"][key] = value
                problems = self.problems(services, "domain")
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(want, problems[0])

    def test_the_services_of_each_mode(self):
        both = dict(resolved_services("domain"), tunnel=resolved_services("tunnel")["tunnel"])
        for mode in ("tunnel", "domain"):
            with self.subTest(mode=mode):
                problems = self.problems(both, mode)
                self.assertEqual(len(problems), 1, problems)
                self.assertIn("the services are app, edge, edge-config, tunnel", problems[0])

    def test_fixed_values_and_tokens_stay_checked(self):
        for mode in ("tunnel", "domain"):
            with self.subTest(mode=mode):
                services = resolved_services(mode)
                services["app"]["environment"]["EDGE_CLIENT_IP_HEADER"] = "X-Real-IP"
                services["app"]["environment"]["TUNNEL_TOKEN"] = "x"
                problems = self.problems(services, mode)
                self.assertEqual(len(problems), 2, problems)

    def test_caddy_pins_must_be_equal(self):
        dockerfile = f"FROM {CADDY} AS caddy\nFROM python:3.12.12-slim\n"

        def compose(copier, edge):
            return f"  edge-config:\n    image: {copier}\n  edge:\n    image: {edge}\n"

        self.assertEqual(self.cc.caddy_pin_problems(dockerfile, compose(CADDY, CADDY)), [])
        for other in (CADDY.replace("b" * 64, "d" * 64), "caddy:2.11.8@sha256:" + "b" * 64, "caddy:2.11.9"):
            for pair in ((CADDY, other), (other, CADDY), (other, other)):
                with self.subTest(pair=pair):
                    problems = self.cc.caddy_pin_problems(dockerfile, compose(*pair))
                    self.assertEqual(len(problems), 1, problems)
                    self.assertIn("change them together", problems[0])
        self.assertIn("cannot read the two caddy images", self.cc.caddy_pin_problems(dockerfile, "services: {}\n")[0])
        self.assertIn(
            "cannot read the two caddy images",
            self.cc.caddy_pin_problems(dockerfile, f"  edge:\n    image: {CADDY}\n")[0],
        )

    def test_the_repository_pins_are_equal(self):
        self.assertEqual(
            self.cc.caddy_pin_problems(self.cc.read(self.cc.DOCKERFILE), self.cc.read(self.cc.COMPOSE_CADDY)), []
        )


PGVECTOR = "pgvector/pgvector:0.8.7-pg17@sha256:" + "e" * 64


def resolved_history(mode):
    """What `docker compose config` resolves with compose.history.yaml on top, in the shape history_problems reads."""
    services = resolved_services(mode)
    build = {"context": "/x", "dockerfile": "Dockerfile", "args": {"HISTORY": "1"}}
    url = "postgresql://coach:stub@db:5432/coach"
    common = {
        "restart": "unless-stopped",
        "security_opt": ["no-new-privileges:true"],
        "cap_drop": ["ALL"],
        "cap_add": ["CHOWN", "DAC_OVERRIDE", "KILL", "SETGID", "SETUID"],
        "logging": {"driver": "json-file", "options": {"max-size": "10m", "max-file": "3"}},
    }
    services["app"].update(build=dict(build), networks={"default": None, "history": None})
    services["app"]["environment"].update(DATABASE_URL=url, POSTGRES_PASSWORD="")
    services["db"] = dict(
        common,
        image=PGVECTOR,
        networks={"history": None},
        cap_add=["CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID"],
        environment={"POSTGRES_USER": "coach", "POSTGRES_DB": "coach", "POSTGRES_PASSWORD": "stub"},
        volumes=[{"type": "volume", "source": "history-db", "target": "/var/lib/postgresql/data"}],
    )
    services["worker"] = dict(
        common,
        build=dict(build),
        networks={"default": None, "history": None},
        environment={
            "ROLE": "worker",
            "HISTORY_SEARCH": "on",
            "DATABASE_URL": url,
            "GARMIN_AUTH": "full",
            "HISTORY_TOKEN_KEY": "stub",
        },
        volumes=[{"type": "volume", "source": "worker-data", "target": "/data"}],
    )
    services["scheduler"] = dict(
        common,
        build=dict(build),
        networks={"history": None},
        environment={"ROLE": "enqueue", "HISTORY_SEARCH": "on", "DATABASE_URL": url},
    )
    networks = {"default": {"name": "p_default"}, "history": {"name": "p_history", "internal": True}}
    return {"services": services, "networks": networks}


class HistoryComposeRules(unittest.TestCase):
    """history_problems: compose.history.yaml's database, worker and scheduler, in both HTTPS modes."""

    def setUp(self):
        self.cc = load()

    def test_the_good_shapes_pass(self):
        for mode in ("tunnel", "domain"):
            with self.subTest(mode=mode):
                self.assertEqual(self.cc.history_problems(resolved_history(mode), mode), [])

    def one(self, config, mode, want):
        problems = self.cc.history_problems(config, mode)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn(want, problems[0])

    def test_no_port_and_the_service_settings(self):
        cases = (
            ("ports", [{"target": 5432, "published": "5432", "protocol": "tcp"}], "publishes a port"),
            ("restart", "always", "restart is 'always'"),
            ("security_opt", [], "no-new-privileges"),
            ("cap_drop", None, "must drop every capability but"),
            (
                "cap_add",
                ["CHOWN", "DAC_OVERRIDE", "FOWNER", "KILL", "NET_RAW", "SETGID", "SETUID"],
                "must drop every capability but",
            ),
            ("logging", {"driver": "local"}, "logs are not rotated"),
            ("network_mode", "host", "network_mode"),
            ("volumes", [{"type": "volume", "source": "coach-data", "target": "/data"}], "coach-data"),
        )
        for name in ("db", "worker", "scheduler"):
            for key, value, want in cases:
                if name == "db" and key == "volumes":
                    continue
                with self.subTest(service=name, key=key):
                    config = resolved_history("tunnel")
                    config["services"][name][key] = value
                    self.one(config, "tunnel", want)
                    self.assertIn(f" {name}: ", self.cc.history_problems(config, "tunnel")[0])

    def test_the_database_stays_inside(self):
        config = resolved_history("domain")
        config["services"]["db"]["networks"] = {"default": None, "history": None}
        problems = self.cc.history_problems(config, "domain")
        self.assertEqual(len(problems), 2, problems)
        self.assertIn("db: on default, which is not internal", problems[0])
        self.assertIn("db: shares default with the edge", problems[1])
        config = resolved_history("tunnel")
        config["networks"]["history"].pop("internal")
        problems = self.cc.history_problems(config, "tunnel")
        self.assertEqual(len(problems), 2, problems)  # db and scheduler both lose their only network's guard
        self.assertIn("db: on history, which is not internal", problems[0])
        config = resolved_history("tunnel")
        config["services"]["db"]["image"] = "pgvector/pgvector:0.8.7-pg17"
        self.one(config, "tunnel", "db: image 'pgvector/pgvector:0.8.7-pg17' is not")
        config = resolved_history("tunnel")
        config["services"]["db"]["volumes"] = [
            {"type": "bind", "source": "/srv/pg", "target": "/var/lib/postgresql/data"}
        ]
        self.one(config, "tunnel", "db: no named volume")
        config = resolved_history("tunnel")
        config["services"]["db"]["environment"]["OWNER_SECRET"] = "x"
        self.one(config, "tunnel", "db: gets OWNER_SECRET")

    def test_worker_and_scheduler_get_none_of_the_apps_settings(self):
        for name in ("worker", "scheduler"):
            for setting in ("OWNER_SECRET", "MCP_BEARER_TOKEN", "PLAN_TOOLS"):
                with self.subTest(service=name, setting=setting):
                    config = resolved_history("tunnel")
                    config["services"][name]["environment"][setting] = "x"
                    self.one(config, "tunnel", f"{name}: gets {setting}")
        config = resolved_history("tunnel")
        config["services"]["scheduler"]["environment"]["GARMIN_AUTH"] = "full"
        self.one(config, "tunnel", "scheduler: gets GARMIN_AUTH; it never calls Garmin")
        config = resolved_history("tunnel")
        config["services"]["scheduler"]["networks"] = {"default": None, "history": None}
        self.one(config, "tunnel", "scheduler: on default, which is not internal")

    def test_roles_and_the_database_url(self):
        config = resolved_history("tunnel")
        config["services"]["scheduler"]["environment"]["ROLE"] = "worker"
        self.one(config, "tunnel", "scheduler: ROLE is 'worker'")
        config = resolved_history("tunnel")
        config["services"]["app"]["environment"].pop("POSTGRES_PASSWORD")
        self.one(config, "tunnel", "app: POSTGRES_PASSWORD is not emptied")
        config = resolved_history("tunnel")
        config["services"]["app"]["networks"] = {"default": None}
        problems = self.cc.history_problems(config, "tunnel")
        self.assertEqual(problems, ["tunnel mode with history: app: shares no network with db"])
        config = resolved_history("tunnel")
        config["services"]["worker"]["environment"]["DATABASE_URL"] = "postgresql://coach:x@elsewhere:5432/coach"
        self.one(config, "tunnel", "worker: DATABASE_URL does not point at the db service")
        config = resolved_history("tunnel")
        del config["services"]["scheduler"]
        self.one(config, "tunnel", "no scheduler service")

    def test_pgvector_pins(self):
        compose = f"  db:\n    image: {PGVECTOR}\n"
        workflow = f"      postgres:\n        image: {PGVECTOR}\n"
        smoke = f'PG_IMAGE="${{SMOKE_PG_IMAGE:-{PGVECTOR}}}"\n'
        self.assertEqual(self.cc.pgvector_pin_problems(compose, workflow, smoke), [])
        problems = self.cc.pgvector_pin_problems(compose, workflow.replace("0.8.7", "0.8.1"), smoke)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("ci.yml uses 0.8.1-pg17@sha256:", problems[0])
        self.assertTrue(problems[0].endswith("; change them together"), problems[0])
        # Security review S10: the tag alone is not enough, in either place.
        for bare_workflow, bare_smoke in (
            (workflow.split("@")[0] + "\n", smoke),
            (workflow, 'PG_IMAGE="${SMOKE_PG_IMAGE:-pgvector/pgvector:0.8.7-pg17}"\n'),
        ):
            problems = self.cc.pgvector_pin_problems(compose, bare_workflow, bare_smoke)
            self.assertEqual(len(problems), 1, problems)
            self.assertIn("uses 0.8.7-pg17; change them together", problems[0])
        problems = self.cc.pgvector_pin_problems("  db:\n    image: pgvector/pgvector:0.8.7-pg17\n", workflow, smoke)
        self.assertIn("cannot read one pgvector", problems[0])

    def test_the_repository_pins_are_equal(self):
        self.assertEqual(
            self.cc.pgvector_pin_problems(
                self.cc.read(self.cc.COMPOSE_HISTORY), self.cc.read(self.cc.WORKFLOW), self.cc.read(self.cc.CI_SMOKE)
            ),
            [],
        )


class SourceRules(unittest.TestCase):
    """source_problems: the published image at one exact version by default; a build only with a build file."""

    def setUp(self):
        self.cc = load()

    def image_mode(self, history):
        services = resolved_history("tunnel")["services"] if history else resolved_services("tunnel")
        for name in ("app", "worker", "scheduler") if history else ("app",):
            services[name].pop("build", None)
            services[name]["image"] = IMAGE + ("-history" if history else "") + ":1.2.2"
        return services

    def build_mode(self, history):
        services = resolved_history("tunnel")["services"] if history else resolved_services("tunnel")
        if not history:
            services["app"]["build"] = {"context": "/x", "dockerfile": "Dockerfile"}
        return services

    def one(self, services, source, history, want):
        problems = self.cc.source_problems(services, "tunnel mode", source, history)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn(want, problems[0])

    def test_the_good_shapes_pass(self):
        for history in (False, True):
            with self.subTest(history=history):
                self.assertEqual(self.cc.source_problems(self.image_mode(history), "t", "image", history), [])
                self.assertEqual(self.cc.source_problems(self.build_mode(history), "t", "build", history), [])

    def test_the_image_is_the_published_one_at_an_exact_version(self):
        for bad in (
            IMAGE + ":latest",
            IMAGE,
            IMAGE + ":1.2",
            IMAGE + ":1",
            "ghcr.io/someone/else:1.2.2",
            IMAGE + "-history:1.2.2",
            IMAGE + ":1.2.2-rc.1",
            "coach-mcp-for-garmin:1.2.2",
            None,
        ):
            with self.subTest(image=bad):
                services = self.image_mode(False)
                services["app"]["image"] = bad
                self.one(services, "image", False, "app: image " + repr(bad) + " is not " + IMAGE + ":X.Y.Z")
        services = self.image_mode(True)
        services["worker"]["image"] = IMAGE + ":1.2.2"  # the server image has no history packages
        self.one(services, "image", True, "worker: image")

    def test_image_mode_never_builds(self):
        services = self.image_mode(False)
        services["app"]["build"] = {"context": "/x"}
        self.one(services, "image", False, "app: has a build; a failed pull would quietly build instead")

    def test_build_mode_builds_and_names_no_image(self):
        services = self.build_mode(False)
        services["app"]["image"] = IMAGE + ":1.2.2"
        self.one(services, "build", False, "app: still names the image")
        services = self.build_mode(False)
        del services["app"]["build"]
        self.one(services, "build", False, "app: not built from the checkout")
        services = self.build_mode(True)
        services["scheduler"]["build"]["args"] = {}
        self.one(services, "build", True, "scheduler: not built with the build argument HISTORY=1")
        services = self.build_mode(False)
        services["app"]["build"]["args"] = {"HISTORY": "1"}
        self.one(services, "build", False, "app: built with HISTORY, without compose.history.yaml")

    def test_the_compose_file_lines_are_setup_shs(self):
        line = self.cc.compose_file_line
        self.assertEqual(line("tunnel", False, "image"), "")
        self.assertEqual(line("domain", True, "image"), "compose.yaml:compose.caddy.yaml:compose.history.yaml")
        self.assertEqual(line("tunnel", False, "build"), "compose.yaml:compose.build.yaml")
        self.assertEqual(
            line("domain", True, "build"),
            "compose.yaml:compose.caddy.yaml:compose.history.yaml:compose.history-build.yaml",
        )
        # scripts/setup.sh writes the same lines (compose_file_for), in the same order.
        setup = self.cc.read(os.path.join(ROOT, "scripts", "setup.sh"))
        for name in ('BUILD_FILE="compose.build.yaml"', 'HISTORY_BUILD_FILE="compose.history-build.yaml"'):
            self.assertIn(name, setup)


class DependabotCompose(unittest.TestCase):
    """dependabot.yml reads the compose files at the top, and every image there is one it can bump and keep pinned."""

    def test_the_docker_compose_entry(self):
        with open(os.path.join(ROOT, ".github", "dependabot.yml"), encoding="utf-8") as f:
            text = f.read()
        entries = re.split(r"(?m)^  - package-ecosystem: ", text)[1:]
        compose = [e for e in entries if e.startswith("docker-compose\n")]
        self.assertEqual(len(compose), 1, "one docker-compose entry")
        entry = compose[0]
        self.assertRegex(entry, r'(?m)^    directory: "/"$')
        self.assertRegex(entry, r"(?m)^    cooldown:\n      default-days: 14$")
        self.assertRegex(entry, r'(?m)^    ignore:\n      - dependency-name: "ivgenich/\*"$')

    def test_every_root_compose_image_is_ours_or_pinned_by_digest(self):
        own = re.compile(r"^\$\{COACH(?:_HISTORY)?_IMAGE:-ghcr\.io/ivgenich/coach-mcp-for-garmin(?:-history)?:[^}]+\}$")
        pinned = re.compile(r"^[a-z0-9][a-z0-9./-]*:[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}$")
        paths = sorted(p for p in os.listdir(ROOT) if re.fullmatch(r"compose(?:\.[\w-]+)?\.ya?ml", p))
        self.assertIn("compose.history.yaml", paths)
        seen = 0
        for name in paths:
            with open(os.path.join(ROOT, name), encoding="utf-8") as f:
                for line in f:
                    match = re.match(r"^\s*(?:image|x-history-image):\s*(?:&[\w-]+\s+)?(.+?)\s*$", line)
                    if not match or match.group(1) in ("!reset null", "*history-image"):
                        continue
                    seen += 1
                    with self.subTest(file=name, image=match.group(1)):
                        self.assertTrue(own.match(match.group(1)) or pinned.match(match.group(1)))
        self.assertGreaterEqual(seen, 5)


if __name__ == "__main__":
    unittest.main()
