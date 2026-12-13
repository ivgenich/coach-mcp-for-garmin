"""What the checks of scripts/ci-checks.py share: the repository's paths, the output helpers, the Dockerfile's
upstream ref, the pins of constraints.txt and the tracked files.
"""

from __future__ import annotations

import os
import re
import subprocess


# This file is scripts/cichecks/common.py: the repository is three folders up.
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DOCKERFILE = os.path.join(ROOT, "Dockerfile")
CONSTRAINTS = os.path.join(ROOT, "constraints.txt")
# The image's build backends: installed by hash before its two source builds, uninstalled after them.
BUILD_REQUIREMENTS = os.path.join(ROOT, "config", "requirements-build.txt")
COMPOSE = os.path.join(ROOT, "compose.yaml")
# HTTPS choice 2 (a domain pointed at the server): compose.caddy.yaml, and the lines scripts/setup.sh
# writes into .env for it.
COMPOSE_CADDY = os.path.join(ROOT, "compose.caddy.yaml")
# History search and training plans: compose.history.yaml on top (COMPOSE_FILE in .env), and the lines
# scripts/setup.sh writes for it. OWNER_SECRET and MCP_BEARER_TOKEN are stubs only to prove they never reach
# the worker, the scheduler or the database.
COMPOSE_HISTORY = os.path.join(ROOT, "compose.history.yaml")
# The images .github/workflows/release-image.yml publishes on a release tag, and the two files that build
# them from the checkout instead (COMPOSE_FILE in .env; SETUP_SOURCE=build scripts/setup.sh writes it).
IMAGE = "ghcr.io/ivgenich/coach-mcp-for-garmin"
HISTORY_IMAGE = IMAGE + "-history"
COMPOSE_BUILD = os.path.join(ROOT, "compose.build.yaml")
COMPOSE_HISTORY_BUILD = os.path.join(ROOT, "compose.history-build.yaml")

UPSTREAM = "garmin-mcp"
UPSTREAM_URL = "https://github.com/Taxuspt/garmin_mcp/archive/{ref}.tar.gz"
# Hash-pinned files of the optional features, installed after constraints.txt's packages: (path, whether
# constraints.txt must pin every package of it). The telemetry pins go in every image, so the full test
# leg's verify-env needs them in constraints.txt; the history pins only in HISTORY=1 images.
FEATURE_REQUIREMENTS = (
    (os.path.join(ROOT, "config", "requirements-telemetry.txt"), True),
    (os.path.join(ROOT, "config", "requirements-history.txt"), False),
)
# Test-only packages (coverage, hypothesis): hash-pinned, never in the image. The CI test legs install them
# after verify-env; a live verify-env accepts them at exactly these pins.
TEST_REQUIREMENTS = os.path.join(ROOT, "config", "requirements-test.txt")


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def say(msg: str) -> None:
    print(f"ci-checks: {msg}", flush=True)


def finish(cmd: str, problems: list[str]) -> int:
    for p in problems:
        say(f"{cmd}: {p}")
    say(f"{cmd}: {'FAIL' if problems else 'PASS'}")
    return 1 if problems else 0


def read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


# --- the Dockerfile ----------------------------------------------------------------------


def dockerfile_ref(text: str) -> str:
    refs = re.findall(r"^ARG GARMIN_MCP_REF=([0-9a-f]{40})$", text, re.M)
    if len(refs) != 1:
        raise ValueError("the Dockerfile must have exactly one `ARG GARMIN_MCP_REF=<40-hex commit>` line")
    return refs[0]


def constraints() -> dict[str, str]:
    pins = {}
    for line in read(CONSTRAINTS).splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            m = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+)", line)
            if not m:
                raise ValueError(f"constraints.txt: not an exact pin: {line!r}")
            pins[norm(m.group(1))] = m.group(2)
    return pins


def hashed_pins(path: str) -> tuple[dict[str, str], list[str]]:
    """({normalised name: version}, problems) of a `--require-hashes` file: every requirement is
    `name==version` followed by at least one --hash=sha256:<64 hex>."""
    rel = os.path.relpath(path, ROOT)
    pins, problems = {}, []
    joined = re.sub(r"\\\n", " ", read(path))
    for line in joined.splitlines():
        line = "" if line.lstrip().startswith("#") else line.strip()
        if not line:
            continue
        words = line.split()
        m = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._-]*)==([A-Za-z0-9.+!-]+)", words[0])
        hashes = [w for w in words[1:] if re.fullmatch(r"--hash=sha256:[0-9a-f]{64}", w)]
        if not m or not hashes or len(hashes) != len(words) - 1:
            problems.append(f"{rel}: not a hash-pinned `name==version --hash=sha256:...` line: {words[0]!r}")
            continue
        name = norm(m.group(1))
        if name in pins:
            problems.append(f"{rel}: {name} is pinned twice")
        pins[name] = m.group(2)
    if not pins:
        problems.append(f"{rel}: no pins")
    return pins, problems


def git_files() -> list[str]:
    out = subprocess.run(
        ["git", "-C", ROOT, "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        capture_output=True,
        check=True,
    ).stdout
    return sorted({p for p in out.decode("utf-8", "surrogateescape").split("\0") if p})
