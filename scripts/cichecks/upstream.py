"""upstream-lag, canary-install and canary-selfcheck: how far the pinned upstream is behind, and the
image's checks run against the newest upstream.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shlex
import subprocess
import sys
import sysconfig
import tempfile
import urllib.error
import urllib.request

from cichecks.common import (
    DOCKERFILE,
    ROOT,
    UPSTREAM,
    UPSTREAM_URL,
    constraints,
    dockerfile_ref,
    finish,
    read,
    say,
)
from cichecks.install import (
    dockerfile_installs,
    pip_output,
    run_pip_steps,
)


# --- upstream lag ------------------------------------------------------------------------

UPSTREAM_REPO = "Taxuspt/garmin_mcp"
UPSTREAM_BRANCH = "main"
# Upstream files the image depends on beyond its tools: ext/ hooks its server module and the tool
# annotations, and the image installs its pyproject's pins (constraints.txt follows uv.lock's versions).
WATCHED_UPSTREAM = ("src/garmin_mcp/__init__.py", "src/garmin_mcp/tool_annotations.py", "pyproject.toml", "uv.lock")
# A change to these fails the check at once: upstream's pins moved, so a bump needs constraints.txt re-checked.
FAIL_ON_UPSTREAM = ("pyproject.toml", "uv.lock")
LAG_MAX_DAYS = 30


def fetch_json(url: str, token: str = "") -> object:
    """GET URL and parse its JSON (GitHub's REST API or PyPI). Raises OSError (urllib's errors) or ValueError."""
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "coach-mcp-ci-checks"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    # The callers build https URLs from constants and the Dockerfile's 40-hex commit, never from input.
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def _when(text: object) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None


def upstream_lag(
    compare: object, now: dt.datetime, max_days: int = LAG_MAX_DAYS
) -> tuple[list[str], list[str], list[str]]:
    """(report lines, warnings, problems) from GitHub's compare answer for GARMIN_MCP_REF...main. A warning for
    any lag; a problem when the oldest commit the image lacks is over MAX_DAYS old or upstream's pins moved
    (FAIL_ON_UPSTREAM). The oldest commit's date is its committer date (when it reached a branch)."""
    if not isinstance(compare, dict) or not isinstance(compare.get("ahead_by"), int):
        return [], ["could not check upstream: GitHub's compare answer has no ahead_by"], []
    status, ahead, behind = compare.get("status"), compare["ahead_by"], compare.get("behind_by") or 0
    warnings: list[str] = []
    problems: list[str] = []
    if behind:
        warnings.append(
            f"GARMIN_MCP_REF is not on upstream {UPSTREAM_BRANCH} ({status}, {behind} commit(s) of "
            "the pin are not there): check that the pinned commit still exists upstream"
        )
    if not ahead:
        return [f"upstream {UPSTREAM_BRANCH} has no commit the image lacks"], warnings, problems
    dates = [
        d
        for c in compare.get("commits") or []
        if isinstance(c, dict)
        for d in [_when(((c.get("commit") or {}).get("committer") or {}).get("date"))]
        if d
    ]
    files = sorted(
        {
            f.get("filename")
            for f in compare.get("files") or []
            if isinstance(f, dict) and isinstance(f.get("filename"), str)
        }
    )
    watched = [f for f in WATCHED_UPSTREAM if f in files]
    lines = [f"upstream {UPSTREAM_BRANCH} is {ahead} commit(s) ahead of GARMIN_MCP_REF"]
    days = None
    if dates:
        oldest = min(dates)
        days = (now - oldest).days
        lines.append(f"the oldest commit the image lacks is from {oldest.date().isoformat()} ({days} days ago)")
    lines.append(
        f"{len(files)} file(s) changed"
        + (
            f"; the ones the image depends on: {', '.join(watched)}"
            if watched
            else "; none the image's hooks depend on"
        )
    )
    lines += [f"  {f}" + ("  <- watched" if f in watched else "") for f in files]
    warnings.append(
        f"upstream garmin_mcp is {ahead} commit(s) ahead of the image's GARMIN_MCP_REF"
        + (f" (oldest {days} days)" if days is not None else "")
        + (f"; changed: {', '.join(watched)}" if watched else "")
    )
    if days is not None and days > max_days:
        problems.append(
            f"the oldest upstream commit the image lacks is {days} days old (over {max_days}): bump "
            "GARMIN_MCP_REF (docs/maintenance.md, Upstream update)"
        )
    moved = [f for f in FAIL_ON_UPSTREAM if f in files]
    if moved:
        problems.append(
            f"upstream changed {' and '.join(moved)}: its pins moved, so bump GARMIN_MCP_REF with "
            "constraints.txt re-checked (docs/maintenance.md, Upstream update)"
        )
    return lines, warnings, problems


def garminconnect_lag(pin: str | None, pypi: object) -> list[str]:
    """Warnings when PyPI has a garminconnect release newer than constraints.txt's pin (never a failure: it
    moves by hand, with the hook tests and a live login)."""
    latest = (pypi.get("info") or {}).get("version") if isinstance(pypi, dict) else None
    if not pin or not isinstance(latest, str):
        return ["could not compare garminconnect with PyPI"]
    if latest == pin:
        return []
    return [
        f"garminconnect {latest} is on PyPI; constraints.txt pins {pin} (a bump needs the hook tests and a "
        "live login: docs/maintenance.md)"
    ]


def cmd_upstream_lag(args, fetch=fetch_json, now: dt.datetime | None = None) -> int:
    now = now or dt.datetime.now(dt.timezone.utc)
    try:
        ref = dockerfile_ref(read(DOCKERFILE))
        pin: str | None = constraints().get("garminconnect")
    except (OSError, ValueError) as e:
        return finish("upstream-lag", [str(e)])
    say(f"upstream-lag: GARMIN_MCP_REF {ref[:12]}")
    url = f"https://api.github.com/repos/{UPSTREAM_REPO}/compare/{ref}...{UPSTREAM_BRANCH}"
    try:
        compare = fetch(url, os.environ.get("GITHUB_TOKEN", ""))
    except (OSError, ValueError) as e:
        lines, warnings, problems = [], [f"could not check upstream ({type(e).__name__}: {e}); try again later"], []
    else:
        lines, warnings, problems = upstream_lag(compare, now, args.max_days)
    try:
        warnings += garminconnect_lag(pin, fetch("https://pypi.org/pypi/garminconnect/json", ""))
    except (OSError, ValueError) as e:
        warnings.append(f"could not compare garminconnect with PyPI ({type(e).__name__})")
    for line in lines:
        say(f"upstream-lag: {line}")
    for w in warnings:
        print(f"::warning title=upstream lag::{w}", flush=True)
    summary = args.summary or os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(
                "## Upstream garmin_mcp\n\n"
                + "".join(f"- {x}\n" for x in warnings + problems)
                + ("\n```\n" + "\n".join(lines) + "\n```\n" if lines else "")
            )
    return finish("upstream-lag", problems)


# --- canary ------------------------------------------------------------------------------

# The weekly canary (.github/workflows/canary.yml) puts upstream's main and garminconnect's newest release over
# the image's pins. A PyPI version it installs must be a plain release number: no pre-release, no URL.
RELEASE_NUMBER = re.compile(r"\d+(\.\d+)*")
# The Dockerfile's self-check RUN writes this .pth file (every Python process then serves upstream's
# `mcp.server.fastmcp` import from ext/mcp2_compat.py) and runs its checks with ext/ copied to EXT_IN_IMAGE.
COMPAT_PTH = "garmin_mcp2_compat.pth"
EXT_IN_IMAGE = "/opt/garmin-ext"
# The console scripts that RUN calls (upstream's sign-in command: does it start at all).
SELFCHECK_SCRIPTS = ("garmin-mcp-auth",)


def canary_steps(
    steps: list[tuple[list[str], dict[str, str]]], ref: str, garminconnect: str
) -> list[tuple[list[str], dict[str, str]]]:
    """install-full's STEPS with upstream at commit REF instead of GARMIN_MCP_REF and without the #sha256=
    fragment (a new commit's archive has no recorded digest), so also without --require-hashes in that step,
    then garminconnect==GARMINCONNECT from the index over the pins, with whatever that release needs beside
    them."""
    pinned = f"{UPSTREAM} @ "

    def swap(words: list[str]) -> list[str]:
        if not any(w.startswith(pinned) for w in words):
            return words
        url = f"{UPSTREAM} @ {UPSTREAM_URL.format(ref=ref)}"
        return [url if w.startswith(pinned) else w for w in words if w != "--require-hashes"]

    swapped = [(swap(words), env) for words, env in steps]
    return swapped + [(["install", f"garminconnect=={garminconnect}"], {})]


def dockerfile_selfchecks(text: str) -> tuple[str, list[list[str]]]:
    """(the line of the .pth file, the checks) of the Dockerfile's self-check RUN (the one that writes
    COMPAT_PTH), with this checkout's ext/ in place of EXT_IN_IMAGE and this Python in place of `python`: its
    `python -c` checks and the console scripts it runs, in order. The HISTORY=1 checks (inside an `if`; the
    canary has no history packages) and the bytecode compile are left out. Raises ValueError for a command it
    does not know, or when the RUN, the .pth line or a check is missing."""
    ext = os.path.join(ROOT, "ext")
    if "'" in ext:
        raise ValueError("the checkout's path has a ' in it: the checks name ext/ in Python quotes")
    runs = [
        line[4:] for line in re.sub(r"\\\n", " ", text).splitlines() if line.startswith("RUN ") and COMPAT_PTH in line
    ]
    if len(runs) != 1:
        raise ValueError(f"the Dockerfile must have exactly one RUN that writes {COMPAT_PTH}")
    pth = ""
    checks: list[list[str]] = []
    for command in runs[0].split("&&"):
        words = shlex.split(command)
        if words[:2] == ["printf", "%s\\n"] and len(words) > 2 and COMPAT_PTH in command:
            pth = words[2].replace(EXT_IN_IMAGE, ext)
        elif words[:2] == ["python", "-c"] and len(words) == 3:
            checks.append([sys.executable, "-c", words[2].replace(EXT_IN_IMAGE, ext)])
        elif words[:1] == ["if"] or words[:3] == ["python", "-m", "compileall"]:
            continue
        elif words[:1] and words[0] in SELFCHECK_SCRIPTS:
            args = [w for w in words[1:] if not w.startswith(">")]
            checks.append([os.path.join(os.path.dirname(sys.executable), words[0]), *args])
        else:
            raise ValueError(f"the self-check RUN runs a command the canary does not know: {command.strip()[:80]!r}")
    if not pth or not any(c[1:2] == ["-c"] for c in checks):
        raise ValueError(f"the self-check RUN must write {COMPAT_PTH} with printf and run `python -c` checks")
    return pth, checks


def cmd_canary_install(args, fetch=fetch_json) -> int:
    try:
        text = read(DOCKERFILE)
        steps, ref = dockerfile_installs(text), dockerfile_ref(text)
        pin = constraints().get("garminconnect")
    except (OSError, ValueError) as e:
        return finish("canary-install", [str(e)])
    try:
        head = fetch(
            f"https://api.github.com/repos/{UPSTREAM_REPO}/commits/{UPSTREAM_BRANCH}",
            os.environ.get("GITHUB_TOKEN", ""),
        )
        pypi = fetch("https://pypi.org/pypi/garminconnect/json", "")
    except (OSError, ValueError) as e:
        return finish("canary-install", [f"cannot ask GitHub or PyPI ({type(e).__name__}: {e}); run it again later"])
    sha = head.get("sha") if isinstance(head, dict) else None
    version = (pypi.get("info") or {}).get("version") if isinstance(pypi, dict) else None
    problems = []
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        problems.append(f"GitHub's answer for upstream {UPSTREAM_BRANCH} has no commit id")
    if not isinstance(version, str) or not RELEASE_NUMBER.fullmatch(version):
        problems.append("PyPI's answer for garminconnect has no plain release number")
    if problems or not isinstance(sha, str) or not isinstance(version, str):
        return finish("canary-install", problems)
    lines = [
        f"upstream garmin_mcp {UPSTREAM_BRANCH} at {sha[:12]} "
        + ("(the image's own GARMIN_MCP_REF)" if sha == ref else f"(the image pins {ref[:12]})"),
        f"garminconnect {version} from PyPI "
        + ("(constraints.txt's own pin)" if version == pin else f"(constraints.txt pins {pin})"),
    ]
    for line in lines:
        say(f"canary-install: {line}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("## Canary\n\n" + "".join(f"- {line}\n" for line in lines))
    problems = run_pip_steps("canary-install", canary_steps(steps, sha, version), args.dry_run)
    if not problems and not args.dry_run:
        # Reported, never a failure: a conflict with a pin is what a bump would meet, and the tests say if it matters.
        for line in pip_output("check"):
            say(f"canary-install: pip check: {line}")
    return finish("canary-install", problems)


def cmd_canary_selfcheck(args) -> int:
    if sys.prefix == sys.base_prefix:
        return finish(
            "canary-selfcheck",
            ["it writes a .pth file into this Python's site-packages: run it in a throwaway venv (python -m venv)"],
        )
    try:
        pth, checks = dockerfile_selfchecks(read(DOCKERFILE))
    except (OSError, ValueError) as e:
        return finish("canary-selfcheck", [str(e)])
    path = os.path.join(sysconfig.get_paths()["purelib"], COMPAT_PTH)
    problems = []
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(pth + "\n")
        # From an empty folder, as the image runs them from /: nothing of the checkout is found by accident.
        with tempfile.TemporaryDirectory(prefix="canary-") as work:
            for argv in checks:
                shown = " ".join([os.path.basename(argv[0]), *argv[1:]])
                shown = shown if len(shown) <= 160 else shown[:157] + "..."
                say(f"canary-selfcheck: {shown}")
                # A console script's own output goes nowhere, as in the Dockerfile (`>/dev/null`): only its exit status counts.
                quiet = subprocess.DEVNULL if argv[1:2] != ["-c"] else None
                code = subprocess.run(argv, cwd=work, check=False, stdout=quiet).returncode
                if code:
                    problems.append(f"exit status {code}: {shown}")
    finally:
        # The test leg that follows runs as CI's full leg does: without the image's .pth file.
        if os.path.exists(path):
            os.remove(path)
    return finish("canary-selfcheck", problems)
