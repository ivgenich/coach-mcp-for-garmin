"""local-pins: which pins the venvs of scripts/ci-local.sh --setup were built from. --write keeps a hash of each
file those venvs are installed from; --check compares, so a run with older packages stops instead of failing (or
passing) tests that CI does not.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re

from cichecks.common import DOCKERFILE, ROOT, finish, read, say

FILE = "pins.json"
# What --setup installs from, beside the Dockerfile's lines below.
PIN_FILES = (
    "constraints.txt",
    "config/requirements-build.txt",
    "config/requirements-core.txt",
    "config/requirements-telemetry.txt",
    "config/requirements-history.txt",
    "config/requirements-test.txt",
    "evals/requirements.txt",
    ".github/ci-requirements.txt",
)
UPSTREAM_LINES = "the Dockerfile's GARMIN_MCP_* lines"


def local_pins() -> dict[str, str]:
    """{what the venvs are built from: its SHA-256}. Of the Dockerfile only the upstream commit and its digest:
    its other lines change without a change in a venv (ci-local.sh compares the Python version itself)."""
    texts = {name: read(os.path.join(ROOT, name)) for name in PIN_FILES}
    texts[UPSTREAM_LINES] = "\n".join(re.findall(r"^ARG GARMIN_MCP_\w+=.*$", read(DOCKERFILE), re.M))
    return {name: hashlib.sha256(text.encode()).hexdigest() for name, text in texts.items()}


def cmd_local_pins(args: argparse.Namespace) -> int:
    path = os.path.join(args.cache, FILE)
    pins = local_pins()
    if args.write:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(pins, f, indent=1)
            f.write("\n")
        say(f"local-pins: wrote {path}")
        return 0
    try:
        built = json.loads(read(path))
        if not isinstance(built, dict):
            raise ValueError("not an object")
    except (OSError, ValueError):
        return finish("local-pins", [f"{path} is missing or unreadable: nothing says which pins the venvs hold"])
    changed = [name for name in sorted({*pins, *built}) if pins.get(name) != built.get(name)]
    return finish("local-pins", [f"{name} changed since the venvs were built" for name in changed])
