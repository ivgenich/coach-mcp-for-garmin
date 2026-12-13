"""install-full, verify-env and pip-check: the image's pip steps replayed from the Dockerfile, and the
installed packages checked against the pins.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys

from cichecks.common import (
    CONSTRAINTS,
    DOCKERFILE,
    ROOT,
    TEST_REQUIREMENTS,
    UPSTREAM,
    UPSTREAM_URL,
    constraints,
    dockerfile_ref,
    finish,
    hashed_pins,
    norm,
    read,
    say,
)


CONSTRAINTS_IN_IMAGE = "/tmp/constraints.txt"  # where the Dockerfile copies constraints.txt
# The first command of the RUN that installs upstream (whitespace collapsed): an empty GARMIN_MCP_SHA256
# (`--build-arg GARMIN_MCP_SHA256=`, an empty Railway variable) leaves `#sha256=` in the URL and pip then
# installs any bytes, so the build stops unless the value is exactly 64 lowercase hex characters.
SHA256_GUARD = re.compile(
    re.escape('if [ "${#GARMIN_MCP_SHA256}" -ne 64 ] || [ -z "${GARMIN_MCP_SHA256##*[!0-9a-f]*}" ]; then echo "')
    + r'[^"`$\\]*'
    + re.escape('" >&2; exit 1; fi')
)
# Packages that come with Python or pip, at any version.
BOOTSTRAP = {"pip", "setuptools", "wheel"}
# `pip check` lines that are deliberate (constraints.txt explains each one).
EXPECTED_CONFLICTS = (
    # Upstream caps mcp<2; the image runs mcp 2.x through ext/mcp2_compat.py.
    re.compile(r"^garmin-mcp \S+ has requirement mcp(?=\S*<2)\S*, but you have mcp 2\.\d+\.\d+\.$"),
    # Upstream requires garminconnect==0.3.2 exactly; the image runs a later 0.3.x (0.3.5 or later, so
    # PYSEC-2026-3467 is closed), pinned apart from upstream since 1.2.2.
    re.compile(
        r"^garmin-mcp \S+ has requirement garminconnect==0\.3\.2, "
        r"but you have garminconnect 0\.3\.(?:[5-9]|[1-9]\d+)\.$"
    ),
)
# `pip check` lines that are deliberate in the venvs with the extra packages (pip-check), beside
# EXPECTED_CONFLICTS: config/requirements-history.txt installs tokenizers without huggingface-hub, and
# langsmith without orjson (langsmith falls back to the standard json module; scripts/lock.py says why).
EXTRA_EXPECTED_CONFLICTS = (
    re.compile(r"^tokenizers \S+ requires huggingface-hub, which is not installed\.$"),
    re.compile(r"^langsmith \S+ requires orjson, which is not installed\.$"),
)


def dockerfile_sha256(text: str) -> str:
    """The SHA-256 the upstream tarball is checked against: pip refuses the archive if its bytes differ."""
    digests = re.findall(r"^ARG GARMIN_MCP_SHA256=([0-9a-f]{64})$", text, re.M)
    if len(digests) != 1:
        raise ValueError(
            "the Dockerfile must have exactly one `ARG GARMIN_MCP_SHA256=<64-hex digest>` line "
            "(the SHA-256 of the upstream archive at GARMIN_MCP_REF)"
        )
    return digests[0]


def dockerfile_copies(text: str) -> dict[str, str]:
    """{path in the image: path in the repository} for each one-file `COPY src dest`."""
    copies = {}
    for m in re.finditer(r"^COPY (?!--)(\S+) (/\S+)$", text, re.M):
        copies[m.group(2)] = os.path.join(ROOT, m.group(1))
    return copies


def dockerfile_installs(text: str) -> list[tuple[list[str], dict[str, str]]]:
    """Every pip step of the Dockerfile's RUN lines, in order, as (pip arguments after `pip`, extra
    environment): `pip install` and `pip uninstall`, files mapped back to the repository file the Dockerfile
    copies there, the upstream URL with GARMIN_MCP_REF and its #sha256=GARMIN_MCP_SHA256 fragment filled
    in, and PIP_NO_INDEX=1 after `export PIP_NO_INDEX=1` in the same RUN. Lines with other shell words (the HISTORY=1 `if`) are not steps.
    Raises ValueError for a pip command CI does not know, when the upstream install, the hashed
    installs and the offline `-c constraints.txt` re-check are missing or out of order, or when the RUN that
    installs upstream does not start with SHA256_GUARD."""
    ref = dockerfile_ref(text)
    digest = dockerfile_sha256(text)
    copies = dockerfile_copies(text)
    joined = re.sub(r"\\\n", " ", text)
    want = f"{UPSTREAM} @ {UPSTREAM_URL.format(ref='${GARMIN_MCP_REF}')}#sha256=${{GARMIN_MCP_SHA256}}"
    steps: list[tuple[list[str], dict[str, str]]] = []
    upstream_at = reqs_at = None
    hashed_at: list[int] = []

    def mapped(words: list[str]) -> list[str]:
        missing = [w for w in words if w.startswith("/") and w not in copies]
        if missing:
            raise ValueError(f"the Dockerfile installs {missing[0]}, which no one-file COPY puts there")
        return [copies.get(w, w) for w in words]

    for line in joined.splitlines():
        if not line.startswith("RUN "):
            continue
        env: dict[str, str] = {}
        commands = line[4:].split("&&")
        guarded = SHA256_GUARD.fullmatch(" ".join(commands[0].split())) is not None
        for command in commands:
            words = shlex.split(command)
            if words == ["export", "PIP_NO_INDEX=1"]:
                env = {"PIP_NO_INDEX": "1"}
                continue
            if words[:1] != ["pip"]:
                continue
            if words[:3] == ["pip", "uninstall", "--yes"] and words[3:4] == ["-r"] and len(words) == 5:
                steps.append((["uninstall", "--yes", "-r"] + mapped(words[4:]), dict(env)))
            elif words[:2] != ["pip", "install"]:
                raise ValueError(f"the Dockerfile runs a pip command CI does not know: {command.strip()!r}")
            elif want in words:
                if words[2:] not in (
                    ["--require-hashes", "--no-deps", want],
                    ["--require-hashes", "--no-deps", "--no-build-isolation", want],
                ):
                    raise ValueError(
                        f"the Dockerfile must run `pip install --require-hashes --no-deps [--no-build-isolation] "
                        f'"{want}"`, nothing else in that step (--require-hashes: pip refuses the URL without '
                        "its #sha256=, and OpenSSF Scorecard counts the install as pinned)"
                    )
                if not guarded:
                    raise ValueError(
                        "the RUN that installs upstream must start by stopping the build unless "
                        "GARMIN_MCP_SHA256 is 64 hex characters (an empty value turns pip's hash check "
                        'off): `if [ "${#GARMIN_MCP_SHA256}" -ne 64 ] || [ -z '
                        '"${GARMIN_MCP_SHA256##*[!0-9a-f]*}" ]; then echo "..." >&2; exit 1; fi`'
                    )
                upstream_at = len(steps)
                filled = want.replace("${GARMIN_MCP_REF}", ref).replace("${GARMIN_MCP_SHA256}", digest)
                steps.append((words[1:-1] + [filled], dict(env)))
            elif any(w.startswith(UPSTREAM + " @ ") for w in words):
                raise ValueError(
                    f'the Dockerfile must install upstream as "{want}": pinned by commit and by '
                    "the archive's SHA-256, nothing else"
                )
            elif words[:4] == ["pip", "install", "-c", CONSTRAINTS_IN_IMAGE]:
                if env.get("PIP_NO_INDEX") != "1":
                    raise ValueError(
                        "the Dockerfile must run `export PIP_NO_INDEX=1` before "
                        f"`pip install -c {CONSTRAINTS_IN_IMAGE} --require-hashes ...`"
                    )
                if words[4:5] != ["--require-hashes"]:
                    raise ValueError(
                        f"the Dockerfile must run `pip install -c {CONSTRAINTS_IN_IMAGE} --require-hashes ...`: "
                        "the re-check installs nothing, and OpenSSF Scorecard counts a pip install without "
                        "--require-hashes as unpinned"
                    )
                reqs_at = len(steps)
                steps.append((["install", "-c", CONSTRAINTS] + words[4:], dict(env)))
            elif "--require-hashes" in words and "-r" in words:
                hashed_at.append(len(steps))
                steps.append((["install"] + mapped(words[2:]), dict(env)))
            else:
                raise ValueError(f"the Dockerfile runs a pip install CI does not know: {command.strip()!r}")
    if upstream_at is None:
        raise ValueError(f'the Dockerfile must run `pip install --require-hashes --no-deps "{want}"`')
    if reqs_at is None or len(steps[reqs_at][0]) <= 4:
        raise ValueError(
            f"the Dockerfile must run `pip install -c {CONSTRAINTS_IN_IMAGE} --require-hashes <requirements>`"
        )
    if not any(i < reqs_at for i in hashed_at):
        raise ValueError(
            f"the Dockerfile must install the hashed packages before `pip install -c "
            f"{CONSTRAINTS_IN_IMAGE} ...`, so that step installs nothing from the index"
        )
    return steps


# --- commands ----------------------------------------------------------------------------


def run_pip_steps(name: str, steps: list[tuple[list[str], dict[str, str]]], dry_run: bool) -> list[str]:
    """Run each pip step in this Python, in order, each printed first; [] or the problem that stopped the run."""
    for words, env in steps:
        cmd = [sys.executable, "-m", "pip", words[0], "--disable-pip-version-check"] + words[1:]
        shown = " ".join(f"{k}={v}" for k, v in env.items())
        say(f"{name}: " + (shown + " " if shown else "") + " ".join(shlex.quote(c) for c in cmd[1:]))
        if not dry_run and subprocess.run(cmd, check=False, env={**os.environ, **env}).returncode != 0:
            return [f"pip {words[0]} failed"]
    return []


def cmd_install_full(args) -> int:
    try:
        steps = dockerfile_installs(read(DOCKERFILE))
    except (OSError, ValueError) as e:
        return finish("install-full", [str(e)])
    return finish("install-full", run_pip_steps("install-full", steps, args.dry_run))


def pip_output(*args: str) -> list[str]:
    """stdout lines of `python -m pip <args>` in this Python (pip check exits 1 on a conflict)."""
    return subprocess.run(
        [sys.executable, "-m", "pip", *args, "--disable-pip-version-check"], capture_output=True, text=True, check=False
    ).stdout.splitlines()


def cmd_verify_env(args) -> int:
    problems = []
    try:
        pins = constraints()
        ref = dockerfile_ref(read(DOCKERFILE))
    except (OSError, ValueError) as e:
        return finish("verify-env", [str(e)])
    check: list[str] | None
    if args.freeze:
        freeze = read(args.freeze).splitlines()
        check = None
    else:
        freeze = pip_output("freeze", "--all")
        check = pip_output("check")
    # A live venv may hold the test-only packages at exactly their pins (installed after this check in CI).
    test_pins: dict[str, str] = {}
    if not args.freeze:
        try:
            test_pins, bad = hashed_pins(TEST_REQUIREMENTS)
        except OSError as e:
            return finish("verify-env", [f"{os.path.relpath(TEST_REQUIREMENTS, ROOT)}: cannot read it ({e.strerror})"])
        problems += bad

    seen, upstream_url, test_seen = {}, None, 0
    for line in (x.strip() for x in freeze):
        if not line or line.startswith("#"):
            continue
        m = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._-]*)(?:==(\S+)| @ (\S+))", line)
        if not m:
            problems.append(f"freeze line not understood: {line!r}")
            continue
        name = norm(m.group(1))
        if name == UPSTREAM:
            upstream_url = (m.group(3) or "").split("#", 1)[0]
        elif m.group(3):
            problems.append(f"{name} is installed from a URL, not pinned by constraints.txt")
        else:
            seen[name] = m.group(2)
    want_url = UPSTREAM_URL.format(ref=ref)
    if upstream_url != want_url:
        problems.append(f"upstream {UPSTREAM} is {upstream_url or 'not installed'}; want {want_url}")
    for name, version in sorted(seen.items()):
        if name in BOOTSTRAP:
            if args.freeze:
                problems.append(
                    f"{name}=={version} is in the image: the Dockerfile must remove it (no audit covers it)"
                )
            continue
        if name not in pins and test_pins.get(name) == version:
            test_seen += 1
            continue
        if name not in pins:
            problems.append(f"{name}=={version} is installed but not pinned by constraints.txt")
        elif pins[name] != version:
            problems.append(f"{name}=={version} is installed; constraints.txt pins {pins[name]}")
    for name in sorted(set(pins) - set(seen)):
        problems.append(f"constraints.txt pins {name}=={pins[name]}, which is not installed (a stale pin?)")

    lines = [x.strip() for x in check or [] if x.strip() and not x.startswith("No broken requirements")]
    for line in lines:
        if not any(p.match(line) for p in EXPECTED_CONFLICTS):
            problems.append(f"pip check: unexpected: {line}")
    for p in EXPECTED_CONFLICTS if check is not None else ():
        if not any(p.match(line) for line in lines):
            say(
                f"verify-env: NOTE: the deliberate conflict {p.pattern!r} is gone; update constraints.txt's comment "
                "and EXPECTED_CONFLICTS"
            )
    say(
        f"verify-env: {len(seen)} packages ({test_seen} test-only), {len(pins)} pins, upstream at {ref[:12]}, "
        + (f"{len(lines)} pip check lines" if check is not None else "no pip check (the image has no pip)")
    )
    return finish("verify-env", problems)


def cmd_pip_check(args) -> int:
    proc = subprocess.run(
        [sys.executable, "-m", "pip", "check", "--disable-pip-version-check"],
        capture_output=True,
        text=True,
        check=False,
    )
    lines = [x.strip() for x in proc.stdout.splitlines() if x.strip()]
    if proc.returncode == 0 and lines == ["No broken requirements found."]:
        lines = []
    elif proc.returncode != 1 or not lines:
        return finish(
            "pip-check",
            [
                f"pip check exited with status {proc.returncode} and no report: "
                + (proc.stderr.strip().splitlines() or ["no output"])[-1][:200]
            ],
        )
    expected = EXPECTED_CONFLICTS + EXTRA_EXPECTED_CONFLICTS
    problems = [f"pip check: unexpected: {line}" for line in lines if not any(p.match(line) for p in expected)]
    say(f"pip-check: {len(lines)} pip check lines, {len(lines) - len(problems)} of them deliberate")
    return finish("pip-check", problems)
