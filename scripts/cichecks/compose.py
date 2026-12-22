"""compose: the compose files resolved with `docker compose config`, and the rules they must keep."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile

from cichecks.common import (
    COMPOSE,
    COMPOSE_BUILD,
    COMPOSE_CADDY,
    COMPOSE_HISTORY,
    COMPOSE_HISTORY_BUILD,
    DOCKERFILE,
    HISTORY_IMAGE,
    IMAGE,
    finish,
    read,
    say,
)
from cichecks.pins import (
    PGVECTOR_IMAGE,
    caddy_images,
)


# Stub settings for the compose check: nothing secret. PORT and
# EDGE_CLIENT_IP_HEADER here must lose to the values compose.yaml fixes.
COMPOSE_STUB_ENV = {"GARMIN_AUTH": "full", "PORT": "9999", "EDGE_CLIENT_IP_HEADER": "X-Real-IP"}
COMPOSE_FIXED = {"PORT": "8080", "EDGE_CLIENT_IP_HEADER": "CF-Connecting-IP"}
COMPOSE_DOMAIN_ENV = {
    "COMPOSE_FILE": "compose.yaml:compose.caddy.yaml",
    "DOMAIN": "coach.example.com",
    "ACME_EMAIL": "ci@example.com",
}
COMPOSE_HISTORY_ENV = {
    "HISTORY_SEARCH": "on",
    "PLAN_TOOLS": "on",
    "POSTGRES_PASSWORD": "ci-stub-not-secret",
    "HISTORY_TOKEN_KEY": "ci-stub-token-key",
    "REPORT_TZ": "UTC",
    "OWNER_SECRET": "ci-stub-owner-secret",
    "MCP_BEARER_TOKEN": "ci-stub-bearer",
}
HISTORY_SERVICES = ("db", "worker", "scheduler")
# Settings of .env that only the app may get.
APP_ONLY_ENV = (
    "OWNER_SECRET",
    "MCP_BEARER_TOKEN",
    "PUBLIC_URL",
    "TUNNEL_TOKEN",
    "PLAN_TOOLS",
    "PLAN_WRITES",
    "PLAN_TRACKING",
    "ACTIVITY_FEEDBACK",
    "CHECKIN",
    "CHECKIN_FORM",
    "RULES_V6",
    "DONE_BY_SIZE",
    "SKILLS",
    "COMPOSE_FILE",
    "DOMAIN",
)
# What each service keeps of Docker's capabilities after cap_drop: [ALL] (compose.yaml and
# compose.history.yaml say what each one is for). A wider or narrower list fails: change both together.
_START_CAPS = {"CHOWN", "DAC_OVERRIDE", "KILL", "SETGID", "SETUID"}
COMPOSE_CAPS = {
    "app": _START_CAPS | {"FOWNER", "NET_BIND_SERVICE"},
    "tunnel": set(),
    "worker": _START_CAPS,
    "scheduler": _START_CAPS,
    "db": {"CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID"},
}


def compose_resolve(
    docker: str, files: dict[str, str], env_text: str, tunnel_env: bool, whole: bool = False
) -> tuple[dict | None, str]:
    """`docker compose config` in a temporary project folder holding copies of FILES ({name: path}) and a
    stub .env, as a user runs it: no -f, so COMPOSE_FILE in .env picks the files. No daemon is used.
    Returns the services, or with WHOLE the whole resolved file (services, networks, volumes)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COMPOSE_", "COACH_"))}
    env["DOCKER_HOST"] = "unix:///nonexistent/docker.sock"  # proves that no daemon is used
    with tempfile.TemporaryDirectory(prefix="ci-compose-") as tmp:
        for name, path in files.items():
            shutil.copyfile(path, os.path.join(tmp, name))
        with open(os.path.join(tmp, ".env"), "w", encoding="utf-8") as f:
            f.write(env_text)
        if tunnel_env:
            with open(os.path.join(tmp, "tunnel.env"), "w", encoding="utf-8") as f:
                f.write("TUNNEL_TOKEN=ci-placeholder\n")
        r = subprocess.run(
            [docker, "compose", "config", "--format", "json"],
            cwd=tmp,
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
    if r.returncode != 0:
        return None, f"docker compose config failed (exit status {r.returncode}): " + " ".join(r.stderr.split())[:300]
    try:
        services = json.loads(r.stdout)["services"]
    except (ValueError, KeyError, TypeError):
        return None, "docker compose config printed no services"
    if not isinstance(services, dict):
        return None, "docker compose config printed no services"
    if whole:
        return json.loads(r.stdout), ""
    return services, ""


def caps_problems(svc: dict, name: str, label: str) -> list[str]:
    """NAME drops every capability and adds back exactly COMPOSE_CAPS[NAME]."""
    want = COMPOSE_CAPS[name]
    if svc.get("cap_drop") == ["ALL"] and set(svc.get("cap_add") or []) == want:
        return []
    return [
        f"{label}: {name}: must drop every capability but {', '.join(sorted(want)) or 'none'} "
        f"(cap_drop {svc.get('cap_drop')!r}, cap_add {svc.get('cap_add')!r})"
    ]


def compose_problems(services: dict, mode: str, edge_image: str | None = None) -> list[str]:
    """The rules of the resolved services. mode "tunnel": compose.yaml alone, app and the Cloudflare tunnel,
    no published port. mode "domain": compose.yaml with compose.caddy.yaml (COMPOSE_FILE in .env), app and
    the Caddy edge; only the edge publishes ports, exactly 80 and 443 (443/udp allowed)."""
    label = f"{mode} mode"
    want = {"app", "tunnel"} if mode == "tunnel" else {"app", "edge", "edge-config"}
    if set(services) != want:
        return [f"{label}: the services are {', '.join(sorted(services)) or 'none'}, not {', '.join(sorted(want))}"]
    problems = []
    for name, svc in sorted(services.items()):
        if name == "edge-config":
            if svc.get("network_mode") != "none":
                problems.append(f"{label}: edge-config: network_mode is {svc.get('network_mode')!r}, not 'none'")
        elif svc.get("network_mode"):
            problems.append(f"{label}: {name}: sets network_mode {svc['network_mode']!r}")
        if name != "edge" and svc.get("ports"):
            way_in = "the tunnel" if mode == "tunnel" else "the edge"
            problems.append(f"{label}: {name}: publishes a port; {way_in} must be the only way in")
    app = services["app"]
    app_env = app.get("environment") or {}
    for key, value in COMPOSE_FIXED.items():
        if app_env.get(key) != value:
            problems.append(
                f"{label}: app: {key} resolves to {app_env.get(key)!r} when .env sets it to "
                f"{COMPOSE_STUB_ENV[key]!r}; compose.yaml must fix it to {value!r}"
            )
    if "TUNNEL_TOKEN" in app_env:
        problems.append(f"{label}: app: gets TUNNEL_TOKEN; tunnel.env must reach the tunnel only")
    if not any(v.get("type") == "volume" and v.get("target") == "/data" for v in app.get("volumes") or []):
        problems.append(f"{label}: app: no named volume mounted at /data")
    problems += caps_problems(app, "app", label)
    if mode == "tunnel":
        problems += caps_problems(services["tunnel"], "tunnel", label)
        if not services["tunnel"].get("read_only"):
            problems.append(f"{label}: tunnel: its file system is not read-only")
        tunnel_env = services["tunnel"].get("environment") or {}
        if "TUNNEL_TOKEN" not in tunnel_env:
            problems.append(f"{label}: tunnel: gets no TUNNEL_TOKEN from tunnel.env")
        leaked = sorted(set(COMPOSE_STUB_ENV) & set(tunnel_env))
        if leaked:
            problems.append(f"{label}: tunnel: gets {', '.join(leaked)} from .env; .env must reach the app only")
        return problems
    edge = services["edge"]
    ports = set()
    for p in edge.get("ports") or []:
        ports.add((p.get("target"), str(p.get("published")), p.get("protocol") or "tcp", p.get("host_ip") or ""))
    allowed = {(80, "80", "tcp", ""), (443, "443", "tcp", "")}
    if not allowed <= ports or ports - allowed - {(443, "443", "udp", "")}:
        shown = ", ".join(f"{h + ':' if h else ''}{pub}:{t}/{proto}" for t, pub, proto, h in sorted(ports, key=str))
        problems.append(
            f"{label}: edge: publishes {shown or 'nothing'}; it must publish exactly 80:80 and 443:443 "
            "(443/udp optional) on every address"
        )
    edge_env = edge.get("environment") or {}
    extra = sorted(set(edge_env) - {"DOMAIN", "ACME_EMAIL"})
    if extra:
        problems.append(
            f"{label}: edge: gets {', '.join(extra)}; only DOMAIN and ACME_EMAIL may reach it "
            "(never env_file: .env, which holds the app's secrets)"
        )
    if edge_env.get("DOMAIN") != COMPOSE_DOMAIN_ENV["DOMAIN"]:
        problems.append(
            f"{label}: edge: DOMAIN resolves to {edge_env.get('DOMAIN')!r}, not .env's {COMPOSE_DOMAIN_ENV['DOMAIN']!r}"
        )
    if edge_image is not None and edge.get("image") != edge_image:
        problems.append(f"{label}: edge: image {edge.get('image')!r} is not the Dockerfile's {edge_image!r}")
    if edge.get("restart") != "unless-stopped":
        problems.append(f"{label}: edge: restart is {edge.get('restart')!r}, not 'unless-stopped'")
    if "no-new-privileges:true" not in (edge.get("security_opt") or []):
        problems.append(f"{label}: edge: no security_opt no-new-privileges:true")
    if edge.get("cap_drop") != ["ALL"] or set(edge.get("cap_add") or []) - {"NET_BIND_SERVICE"}:
        problems.append(
            f"{label}: edge: capabilities: it must drop ALL and add back NET_BIND_SERVICE only "
            f"(cap_drop {edge.get('cap_drop')!r}, cap_add {edge.get('cap_add')!r})"
        )
    logging = edge.get("logging") or {}
    if logging.get("driver") != "json-file" or not (logging.get("options") or {}).get("max-size"):
        problems.append(f"{label}: edge: logs are not rotated (logging: json-file with max-size, like app)")
    volumes = edge.get("volumes") or []
    if any(v.get("source") == "coach-data" for v in volumes):
        problems.append(f"{label}: edge: mounts the app's coach-data volume")
    elif not any(v.get("type") == "volume" and v.get("target") == "/data" for v in volumes):
        problems.append(f"{label}: edge: no named volume of its own at /data for the certificates")
    return problems + edge_config_problems(services, label, edge_image)


def edge_config_problems(services: dict, label: str, edge_image: str | None) -> list[str]:
    """Security review R-1: the edge (root without CAP_DAC_OVERRIDE) reads config/edge.Caddyfile from the
    edge-config volume, where the one-shot edge-config service copied it with mode 0444, so a restrictive
    umask on the host (0640, 0600) cannot stop it. edge-config: the edge's image, no network, read-only,
    no-new-privileges, every capability dropped but DAC_OVERRIDE, no environment, no restart, rotated logs,
    and only the Caddyfile (read-only) and the edge-config volume mounted."""
    problems = []
    edge, copier = services["edge"], services["edge-config"]
    mounts = {v.get("target"): v for v in edge.get("volumes") or []}
    conf = mounts.get("/etc/caddy-edge") or {}
    if conf.get("type") != "volume" or conf.get("source") != "edge-config" or not conf.get("read_only"):
        problems.append(f"{label}: edge: the edge-config volume is not mounted read-only at /etc/caddy-edge")
    if any(v.get("type") == "bind" for v in edge.get("volumes") or []):
        problems.append(
            f"{label}: edge: bind-mounts a host file; a restrictive umask would make it unreadable "
            "(the config comes from edge-config)"
        )
    if "/etc/caddy-edge/Caddyfile" not in (edge.get("command") or []):
        problems.append(f"{label}: edge: the command does not read /etc/caddy-edge/Caddyfile")
    dep = (edge.get("depends_on") or {}).get("edge-config") or {}
    if dep.get("condition") != "service_completed_successfully":
        problems.append(f"{label}: edge: does not wait for edge-config to complete successfully")
    if edge_image is not None and copier.get("image") != edge_image:
        problems.append(f"{label}: edge-config: image {copier.get('image')!r} is not the Dockerfile's {edge_image!r}")
    if copier.get("restart") not in (None, "no"):
        problems.append(f"{label}: edge-config: restart is {copier.get('restart')!r}; it runs once per up")
    if not copier.get("read_only"):
        problems.append(f"{label}: edge-config: the file system is not read-only")
    if "no-new-privileges:true" not in (copier.get("security_opt") or []):
        problems.append(f"{label}: edge-config: no security_opt no-new-privileges:true")
    if copier.get("cap_drop") != ["ALL"] or set(copier.get("cap_add") or []) != {"DAC_OVERRIDE"}:
        problems.append(
            f"{label}: edge-config: capabilities: it must drop ALL and add back DAC_OVERRIDE only "
            f"(cap_drop {copier.get('cap_drop')!r}, cap_add {copier.get('cap_add')!r})"
        )
    if copier.get("environment"):
        problems.append(f"{label}: edge-config: gets {', '.join(sorted(copier['environment']))}; it needs none")
    if not _rotated(copier):
        problems.append(f"{label}: edge-config: logs are not rotated (logging: json-file with max-size, like app)")
    got = sorted((v.get("type"), v.get("target"), bool(v.get("read_only"))) for v in copier.get("volumes") or [])
    want = [("bind", "/source/Caddyfile", True), ("volume", "/edge-config", False)]
    sources = {v.get("target"): v.get("source") or "" for v in copier.get("volumes") or []}
    if (
        got != want
        or not sources.get("/source/Caddyfile", "").endswith("edge.Caddyfile")
        or sources.get("/edge-config") != "edge-config"
    ):
        problems.append(
            f"{label}: edge-config: mounts {got}; it must mount only config/edge.Caddyfile read-only "
            "at /source/Caddyfile and the edge-config volume at /edge-config"
        )
    return problems


def _rotated(svc: dict) -> bool:
    logging = svc.get("logging") or {}
    return logging.get("driver") == "json-file" and bool((logging.get("options") or {}).get("max-size"))


def history_problems(config: dict, mode: str) -> list[str]:
    """The rules of compose.history.yaml on top of a mode (tunnel or domain): db, worker and scheduler publish
    nothing and restart unless stopped, with no-new-privileges and rotated logs (source_problems has where app,
    worker and scheduler come from); db runs a digest-pinned pgvector image on internal networks only, which neither the
    tunnel nor the edge joins, with a named volume of its own; worker and scheduler get none of the app's own
    settings (the owner secret, the bearer token, the plan switches), the scheduler no Garmin setting and no
    way out; the app keeps the bare Postgres password from Caddy."""
    label = f"{mode} mode with history"
    way_in = "tunnel" if mode == "tunnel" else "edge"
    services = config.get("services") or {}
    networks = config.get("networks") or {}
    missing = [n for n in HISTORY_SERVICES if n not in services]
    if missing:
        return [f"{label}: no {', '.join(missing)} service"]
    problems = []
    for name in HISTORY_SERVICES:
        svc = services[name]
        if svc.get("ports"):
            problems.append(f"{label}: {name}: publishes a port; only the app may be reached, through the {way_in}")
        if svc.get("network_mode"):
            problems.append(f"{label}: {name}: sets network_mode {svc['network_mode']!r}")
        if svc.get("restart") != "unless-stopped":
            problems.append(f"{label}: {name}: restart is {svc.get('restart')!r}, not 'unless-stopped'")
        if "no-new-privileges:true" not in (svc.get("security_opt") or []):
            problems.append(f"{label}: {name}: no security_opt no-new-privileges:true")
        if not _rotated(svc):
            problems.append(f"{label}: {name}: logs are not rotated (logging: json-file with max-size, like app)")
        problems += caps_problems(svc, name, label)
        if any(v.get("source") == "coach-data" for v in svc.get("volumes") or []):
            problems.append(f"{label}: {name}: mounts the app's coach-data volume")
        if name != "db":
            leaked = sorted(set(svc.get("environment") or {}) & set(APP_ONLY_ENV))
            if leaked:
                problems.append(f"{label}: {name}: gets {', '.join(leaked)}; only the app may (never env_file: .env)")
    for name, role in (("worker", "worker"), ("scheduler", "enqueue")):
        env = services[name].get("environment") or {}
        if env.get("ROLE") != role or env.get("HISTORY_SEARCH") != "on":
            problems.append(
                f"{label}: {name}: ROLE is {env.get('ROLE')!r} and HISTORY_SEARCH "
                f"{env.get('HISTORY_SEARCH')!r}, not {role!r} and 'on'"
            )
    garmin = sorted(
        k for k in services["scheduler"].get("environment") or {} if k.startswith("GARMIN_") or k == "HISTORY_TOKEN_KEY"
    )
    if garmin:
        problems.append(f"{label}: scheduler: gets {', '.join(garmin)}; it never calls Garmin")
    db = services["db"]
    if not PGVECTOR_IMAGE.match(db.get("image") or ""):
        problems.append(f"{label}: db: image {db.get('image')!r} is not pgvector/pgvector:<tag>@sha256:<digest>")
    extra = sorted(set(db.get("environment") or {}) - {"POSTGRES_USER", "POSTGRES_DB", "POSTGRES_PASSWORD"})
    if extra:
        problems.append(f"{label}: db: gets {', '.join(extra)}; only POSTGRES_USER, POSTGRES_DB and POSTGRES_PASSWORD")
    if not any(
        v.get("type") == "volume" and v.get("target") == "/var/lib/postgresql/data" for v in db.get("volumes") or []
    ):
        problems.append(f"{label}: db: no named volume at /var/lib/postgresql/data")

    def nets(name: str) -> set:
        return set((services.get(name) or {}).get("networks") or {"default": None})

    for name in ("db", "scheduler"):
        open_nets = sorted(n for n in nets(name) if not (networks.get(n) or {}).get("internal"))
        if open_nets:
            problems.append(f"{label}: {name}: on {', '.join(open_nets)}, which is not internal; it needs no way out")
    shared = sorted(nets("db") & nets(way_in))
    if shared:
        problems.append(
            f"{label}: db: shares {', '.join(shared)} with the {way_in}; only app, worker and scheduler may reach it"
        )
    for name in ("app", "worker", "scheduler"):
        if not nets(name) & nets("db"):
            problems.append(f"{label}: {name}: shares no network with db")
    if (services["app"].get("environment") or {}).get("POSTGRES_PASSWORD") != "":
        problems.append(f"{label}: app: POSTGRES_PASSWORD is not emptied; Caddy would get it from .env")
    for name in ("app", "worker", "scheduler"):
        if "@db:5432/" not in ((services[name].get("environment") or {}).get("DATABASE_URL") or ""):
            problems.append(f"{label}: {name}: DATABASE_URL does not point at the db service")
    return problems


def source_problems(services: dict, label: str, source: str, history: bool) -> list[str]:
    """Where the project's own containers come from. source "image" (the default): the image the release
    published, by one exact version, and nothing to build: without history the app runs IMAGE, with history
    app, worker and scheduler run HISTORY_IMAGE. source "build" (compose.build.yaml, or
    compose.history-build.yaml after compose.history.yaml): each is built from the checkout and names no
    image, so nothing is pulled in its place; with history the build argument is HISTORY=1."""
    image = HISTORY_IMAGE if history else IMAGE
    problems = []
    for name in ("app", "worker", "scheduler") if history else ("app",):
        svc = services.get(name) or {}
        build = svc.get("build") or {}
        if source == "image":
            if not re.fullmatch(re.escape(image) + r":\d+\.\d+\.\d+", svc.get("image") or ""):
                problems.append(
                    f"{label}: {name}: image {svc.get('image')!r} is not {image}:X.Y.Z (the published "
                    "image at one exact version, never latest)"
                )
            if build:
                problems.append(
                    f"{label}: {name}: has a build; a failed pull would quietly build instead "
                    "(building belongs in compose.build.yaml and compose.history-build.yaml)"
                )
            continue
        if not build:
            problems.append(f"{label}: {name}: not built from the checkout")
        if svc.get("image"):
            problems.append(
                f"{label}: {name}: still names the image {svc['image']!r}; the build file must "
                "reset it (image: !reset null)"
            )
        args = build.get("args") or {}
        if history and str(args.get("HISTORY")) != "1":
            problems.append(f"{label}: {name}: not built with the build argument HISTORY=1")
        if not history and "HISTORY" in args:
            problems.append(f"{label}: {name}: built with HISTORY, without compose.history.yaml")
    return problems


def compose_file_line(mode: str, history: bool, source: str) -> str:
    """The COMPOSE_FILE line scripts/setup.sh writes for that choice ("" for the tunnel alone: no line)."""
    names = ["compose.yaml"]
    if mode == "domain":
        names.append("compose.caddy.yaml")
    if history:
        names.append("compose.history.yaml")
    if source == "build":
        names.append("compose.history-build.yaml" if history else "compose.build.yaml")
    return ":".join(names) if len(names) > 1 else ""


def cmd_compose(args) -> int:
    """compose.yaml resolves without a daemon, alone and with compose.caddy.yaml, compose.history.yaml and the
    two build files, and the resolved services keep the rules of DEPLOY's design (compose_problems,
    history_problems, source_problems)."""
    if not os.path.isfile(COMPOSE):
        say("compose: no compose.yaml, nothing to check")
        return finish("compose", [])
    docker = shutil.which("docker")
    if not docker:
        return finish("compose", ["the docker CLI is not installed (it needs no daemon for this check)"])
    files = {
        os.path.basename(path): path
        for path in (COMPOSE, COMPOSE_CADDY, COMPOSE_HISTORY, COMPOSE_BUILD, COMPOSE_HISTORY_BUILD)
        if os.path.isfile(path)
    }
    edge_image = None
    if "compose.caddy.yaml" in files:
        try:
            image, _ = caddy_images(read(DOCKERFILE), "")
        except OSError as e:
            return finish("compose", [str(e)])
        edge_image = image[0] if len(image) == 1 else None
    stub = "".join(f"{k}={v}\n" for k, v in COMPOSE_STUB_ENV.items())
    problems = []
    for source in ("image", "build"):
        for history in (False, True):
            for mode in ("tunnel", "domain"):
                line = compose_file_line(mode, history, source)
                if any(name not in files for name in (line or "compose.yaml").split(":")):
                    continue
                label = (
                    f"{mode} mode"
                    + (" with history" if history else "")
                    + (", built from source" if source == "build" else "")
                )
                text = stub
                if mode == "domain":
                    # The lines scripts/setup.sh writes, and no tunnel.env at all.
                    text += "".join(f"{k}={v}\n" for k, v in COMPOSE_DOMAIN_ENV.items() if k != "COMPOSE_FILE")
                if history:
                    text += "".join(f"{k}={v}\n" for k, v in COMPOSE_HISTORY_ENV.items())
                if line:
                    # Tunnel mode alone has no line: the other files lie next to compose.yaml, and nothing reads them.
                    text += f"COMPOSE_FILE={line}\n"
                config, error = compose_resolve(docker, files, text, tunnel_env=mode == "tunnel", whole=True)
                if config is None:
                    problems.append(f"{label}: {error}")
                    continue
                services = config["services"]
                base = {k: v for k, v in services.items() if not history or k not in HISTORY_SERVICES}
                found = compose_problems(base, mode, edge_image if mode == "domain" else None)
                if history:
                    found += history_problems(config, mode)
                found += source_problems(services, f"{mode} mode", source, history)
                problems += [
                    p.replace(f"{mode} mode with history:", f"{label}:", 1).replace(f"{mode} mode:", f"{label}:", 1)
                    for p in found
                ]
                say(
                    f"compose: {label}: services {', '.join(sorted(services))}; "
                    f"COMPOSE_FILE={line or '(none)'}, stub settings, no daemon"
                )
    return finish("compose", problems)
