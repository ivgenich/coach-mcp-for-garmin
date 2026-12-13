#!/usr/bin/env python3
"""Regenerate, or check, every hash-pinned requirements file of this repository.

    scripts/lock.sh                    # rewrite all of them (run this, not lock.py: see below)
    scripts/lock.sh --check            # write nothing; exit 1 when a file would change
    scripts/lock.sh core telemetry     # only these
    scripts/lock.sh --upgrade history  # let the file's own packages move (two-week cooldown)

scripts/lock.sh builds a throwaway Python 3.14 virtual environment, installs the generator's own tools
into it by hash (scripts/lock-tools.txt: pip and pip-tools at fixed versions, so two people get the same
bytes) and runs this file there. Nothing is installed anywhere else, and nothing but PyPI is read.

The files (NAME: file):

    tools      scripts/lock-tools.txt              pip and pip-tools, for this script
    build      config/requirements-build.txt       hatchling, setuptools, wheel
    core       config/requirements-core.txt        the requirement list of the Dockerfile's offline re-check
    key        config/garmin-key-client.txt        Garmin's Personal API client alone
    telemetry  config/requirements-telemetry.txt   the OpenTelemetry SDK and OTLP/HTTP exporter
    history    config/requirements-history.txt     history search (HISTORY=1 images)
    test       config/requirements-test.txt        coverage and hypothesis
    fuzz       config/requirements-fuzz.txt        atheris, for CI's fuzz job (Linux x86_64 only)
    ci         .github/ci-requirements.txt         pip-compile of .github/ci-requirements.in
    evals      evals/requirements.txt              pip-compile of evals/requirements.in

How a hashed file is made. Each has a recipe below: the requirements pip resolves for real
(`pip install --dry-run --ignore-installed --report`), under constraints.txt where the file's header says
so. Versions do not move on their own: the file's present pins are passed as constraints too (but a pin of
constraints.txt always wins over the file's own), so a run changes only what a changed input forces (a new
pin in constraints.txt, a new requirement in the Dockerfile). `--upgrade NAME` drops the file's own pins for one run and, for the files that are not
governed by constraints.txt, adds `--uploaded-prior-to` 14 days ago: the same two-week cooldown
.github/dependabot.yml applies. constraints.txt itself is edited by hand; a pin there that PyPI got less
than 14 days ago is reported as a NOTE (the owner decides about an exception).

Then, for each package of the result, the sha256 of the files PyPI lists for that version (the JSON API)
that a Python 3.14 could install: wheels tagged cp314, abi3 (cp3X, X <= 14) or py3; when a version has
wheels for cp314 itself, its abi3 wheels are left out, as pip on 3.14 never picks them. The platforms
differ per file, as they did when each was first written (its `scope`):
    image   manylinux x86_64 and aarch64, macOS, and pure wheels (what the image and a developer's Mac use)
    posix   every manylinux architecture, macOS, and pure wheels
    all     every platform
A version with no wheel gets its sdist's hash (fitparse). The header of each file (its leading comment
lines) is kept as it is: edit the date and the story there by hand. Package lines are written with the
normalised name (lower case, "-") in the order of the names the packages give themselves, lower-cased
("typing-inspection" before "typing_extensions": the order the files always had); hashes are sorted by
value. So the output does not depend on the order PyPI or pip returns.

The two pip-compile files are rewritten with the command in their headers, run from the repository root, plus
`--no-reuse-hashes` (pip-compile leaves it out of the header): pip-compile would otherwise keep the hashes a pin
already has in the file, so a pin edited by hand would keep its old version's hashes and `--check` would say "same".

Standard library only (plus the pip and pip-compile of the environment it runs in).
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONSTRAINTS = "constraints.txt"
DOCKERFILE = "Dockerfile"
PYPI_JSON = "https://pypi.org/pypi/{name}/{version}/json"
COOLDOWN_DAYS = 14
PYTHON_MINOR = 14  # the image's Python (FULL_PYTHON in ci.yml); lock.sh refuses another one
# The cross-platform resolve the history and test files' headers describe.
LINUX_TARGET = (
    "--platform",
    "manylinux_2_28_x86_64",
    "--platform",
    "manylinux2014_x86_64",
    "--python-version",
    f"3.{PYTHON_MINOR}",
    "--implementation",
    "cp",
    "--only-binary=:all:",
)

# name -> recipe. requirements: what pip resolves ("@dockerfile": the quoted list of the Dockerfile's
# `pip install -c /tmp/constraints.txt` re-check; "name==" takes the version from constraints.txt, or from
# the file's own pin when constraints.txt has none). constrained: resolve under constraints.txt.
# minus: recipes whose packages are left out of this file (they are installed from that file).
# pinned_alone: packages added without their dependencies, at the file's own pin. left_out: packages of the
# resolve this file leaves out on purpose (each with its reason beside it; scripts/cichecks/install.py's
# EXTRA_EXPECTED_CONFLICTS lists the `pip check` line each one causes). cooldown: `--upgrade` adds
# --uploaded-prior-to. oneline: "name==version --hash=..." on one line (the key client's file).
RECIPES = {
    "tools": {
        "file": "scripts/lock-tools.txt",
        "requirements": ("pip==", "pip-tools=="),
        "scope": "all",
        "cooldown": True,
    },
    "build": {
        "file": "config/requirements-build.txt",
        "requirements": ("hatchling", "setuptools", "wheel"),
        "scope": "image",
        "cooldown": True,
    },
    "core": {
        "file": "config/requirements-core.txt",
        "requirements": ("@dockerfile",),
        "constrained": True,
        "scope": "image",
        "minus": ("telemetry", "key"),
    },
    "key": {
        "file": "config/garmin-key-client.txt",
        "requirements": ("garmin-connect-personal-api-python==",),
        "constrained": True,
        "no_deps": True,
        "scope": "image",
        "oneline": True,
    },
    "telemetry": {
        "file": "config/requirements-telemetry.txt",
        "requirements": ("opentelemetry-sdk==", "opentelemetry-exporter-otlp-proto-http=="),
        "constrained": True,
        "scope": "all",
        "minus": ("core",),
    },
    "history": {
        "file": "config/requirements-history.txt",
        "requirements": (
            "langchain-core",
            "langchain-classic",
            "langchain-postgres",
            "onnxruntime",
            "numpy",
            "psycopg[binary]",
            "pgvector",
        ),
        "constrained": True,
        "target": LINUX_TARGET,
        "scope": "posix",
        "minus": ("core",),
        "pinned_alone": ("tokenizers",),
        # orjson: only langsmith requires it, and langsmith falls back to the standard json module without it
        # (langsmith/_internal/_orjson.py). Left out since 1.4.1: orjson 3.13.0 has four memory-safety
        # advisories with no fixed release (PYSEC-2026-4403 to 4406), and history search needs no fast JSON.
        "left_out": ("orjson",),
        "cooldown": True,
    },
    "test": {
        "file": "config/requirements-test.txt",
        "requirements": ("coverage", "hypothesis"),
        "constrained": True,
        "target": LINUX_TARGET,
        "scope": "posix",
        "minus": ("core",),
        "cooldown": True,
    },
    # atheris has wheels for Linux x86_64 only, and no dependency: resolved for that platform, from any machine.
    "fuzz": {
        "file": "config/requirements-fuzz.txt",
        "requirements": ("atheris",),
        "target": LINUX_TARGET,
        "scope": "posix",
        "cooldown": True,
    },
}
PIP_COMPILE = {
    "ci": (".github/ci-requirements.txt", ".github/ci-requirements.in"),
    "evals": ("evals/requirements.txt", "evals/requirements.in"),
}
PIP_COMPILE_ARGS = ("--allow-unsafe", "--generate-hashes", "--no-emit-index-url", "--strip-extras")
ORDER = ("tools", "build", "core", "key", "telemetry", "history", "test", "fuzz", "ci", "evals")

PIN_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s\\;]+)")
HASH_RE = re.compile(r"--hash=sha256:([0-9a-f]{64})")
WHEEL_RE = re.compile(
    r"^(?P<name>.+?)-(?P<version>[^-]+)(?:-(?P<build>\d[^-]*))?-(?P<py>[^-]+)-(?P<abi>[^-]+)"
    r"-(?P<plat>[^-]+)\.whl$"
)
IMAGE_ARCHES = ("_x86_64", "_aarch64")


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def say(text: str) -> None:
    print(f"lock: {text}", flush=True)


def read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as handle:
        return handle.read()


def split_header(text: str) -> tuple[str, str]:
    """(the leading comment and blank lines, the rest)."""
    lines = text.splitlines(keepends=True)
    cut = next((i for i, line in enumerate(lines) if line.strip() and not line.startswith("#")), len(lines))
    return "".join(lines[:cut]), "".join(lines[cut:])


def pins_of(text: str) -> dict[str, str]:
    """{normalised name: version} of every `name==version` line."""
    out = {}
    for line in text.splitlines():
        m = PIN_RE.match(line)
        if m:
            out[norm(m.group(1))] = m.group(2)
    return out


def dockerfile_requirements(text: str) -> list[str]:
    """The quoted requirements of the Dockerfile's offline re-check
    (`pip install -c /tmp/constraints.txt --require-hashes ...`)."""
    m = re.search(r"pip install -c /tmp/constraints\.txt --require-hashes((?:\s*\\\n\s*\"[^\"\n]+\")+)", text)
    if not m:
        raise ValueError("Dockerfile: the `pip install -c /tmp/constraints.txt --require-hashes` list was not found")
    return re.findall(r"\"([^\"\n]+)\"", m.group(1))


# --- which of a version's files a Python 3.14 could install -------------------------------------------------


def wheel_tags(filename: str):
    """(python tags, abi tags, platform tags) of a wheel file name, or None."""
    m = WHEEL_RE.match(filename)
    if not m:
        return None
    return m.group("py").split("."), m.group("abi").split("."), m.group("plat").split(".")


def wheel_kind(pys: list[str], abis: list[str]) -> str:
    """ "cp": built for CPython 3.14 itself; "abi3": the stable ABI of 3.14 or older; "pure": any Python 3;
    "": a Python 3.14 cannot install it."""
    own = f"cp3{PYTHON_MINOR}"
    if own in pys and own in abis:
        return "cp"
    if "abi3" in abis and any(re.fullmatch(r"cp3\d+", p) and int(p[3:]) <= PYTHON_MINOR for p in pys):
        return "abi3"
    if "none" in abis and any(re.fullmatch(r"py3\d*", p) for p in pys):
        return "pure"
    return ""


def platform_in_scope(plats: list[str], scope: str) -> bool:
    if scope == "all":
        return True
    for plat in plats:
        if plat == "any" or plat.startswith("macosx"):
            return True
        if plat.startswith("manylinux") and (scope == "posix" or plat.endswith(IMAGE_ARCHES)):
            return True
    return False


def wanted_hashes(files: list[dict], scope: str) -> list[str]:
    """The sha256 of the files to pin (see the module text), sorted. Raises ValueError when none fits."""
    kinds: dict[str, list[str]] = {"cp": [], "abi3": [], "pure": []}
    for item in files:
        tags = wheel_tags(item["filename"])
        if tags is None:
            continue
        pys, abis, plats = tags
        kind = wheel_kind(pys, abis)
        if kind and platform_in_scope(plats, scope):
            kinds[kind].append(item["digests"]["sha256"])
    wheels = kinds["pure"] + (kinds["cp"] or kinds["abi3"])
    if wheels:
        return sorted(wheels)
    sdists = sorted(item["digests"]["sha256"] for item in files if item.get("packagetype") == "sdist")
    if not sdists:
        raise ValueError(f"PyPI lists no wheel for Python 3.{PYTHON_MINOR} and no sdist")
    return sdists


class PyPI:
    def __init__(self, cache: str):
        self.cache = cache

    def release(self, name: str, version: str) -> dict:
        path = os.path.join(self.cache, f"{norm(name)}-{version}.json")
        if not os.path.exists(path):
            url = PYPI_JSON.format(name=norm(name), version=version)
            request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "lock.py"})
            with urllib.request.urlopen(request, timeout=60) as answer:
                data = answer.read()
            with open(path, "wb") as handle:
                handle.write(data)
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)

    def files(self, name: str, version: str) -> list[dict]:
        files = [f for f in self.release(name, version).get("urls", []) if not f.get("yanked")]
        if not files:
            raise ValueError("PyPI lists no file that is not yanked")
        return files

    def uploaded(self, name: str, version: str) -> datetime.datetime:
        stamps = [f["upload_time_iso_8601"] for f in self.files(name, version)]
        return datetime.datetime.fromisoformat(min(stamps).replace("Z", "+00:00"))


# --- one hashed file ----------------------------------------------------------------------------------


def resolve(
    requirements: list[str], constraint_files: list[str], extra: tuple[str, ...], work: str
) -> dict[str, tuple[str, str]]:
    """{normalised name: (version, the name in the package's metadata)} of pip's real resolve of
    `requirements` (nothing is installed)."""
    report = os.path.join(work, "report.json")
    cmd = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--disable-pip-version-check",
        "--quiet",
        "--dry-run",
        "--ignore-installed",
        "--report",
        report,
    ]
    for path in constraint_files:
        cmd += ["-c", path]
    if extra:
        cmd += ["--target", os.path.join(work, "target"), *extra]
    done = subprocess.run(cmd + requirements, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise ValueError("pip could not resolve " + " ".join(requirements) + ":\n" + done.stderr.strip()[-2000:])
    with open(report, encoding="utf-8") as handle:
        items = json.load(handle)["install"]
    return {norm(i["metadata"]["name"]): (i["metadata"]["version"], i["metadata"]["name"]) for i in items}


def body_text(pins: dict[str, tuple[str, str]], hashes: dict[str, list[str]], oneline: bool) -> str:
    out = []
    for name in sorted(pins, key=lambda n: pins[n][1].lower()):
        version = pins[name][0]
        if oneline:
            out.append(f"{name}=={version} " + " ".join(f"--hash=sha256:{h}" for h in hashes[name]) + "\n")
        else:
            out.append(f"{name}=={version} \\\n" + " \\\n".join(f"    --hash=sha256:{h}" for h in hashes[name]) + "\n")
    return "".join(out)


def build_hashed(name: str, pypi: PyPI, work: str, upgrade: bool, today: datetime.date) -> str:
    """The new text of recipe `name`'s file."""
    recipe = RECIPES[name]
    header, body = split_header(read(recipe["file"]))
    own = pins_of(body)
    pinned = pins_of(read(CONSTRAINTS))
    requirements = []
    for req in recipe["requirements"]:
        if req == "@dockerfile":
            requirements += dockerfile_requirements(read(DOCKERFILE))
        elif req.endswith("=="):
            version = pinned.get(norm(req[:-2])) if recipe.get("constrained") else None
            version = version or own.get(norm(req[:-2]))
            if version is None:
                raise ValueError(f"{recipe['file']}: no pin for {req[:-2]} (constraints.txt or the file itself)")
            requirements.append(req + version)
        else:
            requirements.append(req)
    constraint_files = [os.path.join(ROOT, CONSTRAINTS)] if recipe.get("constrained") else []
    extra = tuple(recipe.get("target", ()))
    if recipe.get("no_deps"):
        extra += ("--no-deps",)
    if upgrade and recipe.get("cooldown"):
        cutoff = today - datetime.timedelta(days=COOLDOWN_DAYS)
        extra += ("--uploaded-prior-to", f"{cutoff.isoformat()}T00:00:00Z")
    # The file's own pins hold its versions still; where constraints.txt pins a package, that pin is the one
    # that counts (moving it there is how a package of such a file is bumped).
    held = {pkg: version for pkg, version in own.items() if not (recipe.get("constrained") and pkg in pinned)}
    if not upgrade and held:
        own_file = os.path.join(work, f"own-{name}.txt")
        with open(own_file, "w", encoding="utf-8") as handle:
            handle.write("".join(f"{pkg}=={version}\n" for pkg, version in sorted(held.items())))
        constraint_files.append(own_file)
    pins = resolve(requirements, constraint_files, extra, work)
    for other in recipe.get("minus", ()):
        for pkg in pins_of(read(RECIPES[other]["file"])):
            pins.pop(pkg, None)
    for pkg in recipe.get("left_out", ()):
        if pins.pop(norm(pkg), None) is None:
            say(f"NOTE: {recipe['file']}: {pkg} is left out on purpose but the resolve no longer has it")
    for pkg in recipe.get("pinned_alone", ()):
        if norm(pkg) not in own:
            raise ValueError(f"{recipe['file']}: {pkg} is added by hand at its own pin, which is missing")
        pins[norm(pkg)] = (own[norm(pkg)], pkg)
    hashes = {}
    for pkg, (version, _raw) in sorted(pins.items()):
        try:
            hashes[pkg] = wanted_hashes(pypi.files(pkg, version), recipe["scope"])
            age = (datetime.datetime.now(datetime.timezone.utc) - pypi.uploaded(pkg, version)).days
        except (OSError, ValueError, KeyError) as exc:
            raise ValueError(f"{recipe['file']}: {pkg}=={version}: {exc}") from exc
        if age < COOLDOWN_DAYS:
            say(
                f"NOTE: {recipe['file']}: {pkg}=={version} was uploaded {age} days ago, inside the "
                f"{COOLDOWN_DAYS}-day cooldown (.github/dependabot.yml): the owner decides about an exception"
            )
    return header + body_text(pins, hashes, bool(recipe.get("oneline")))


def build_compiled(name: str, work: str, upgrade: bool) -> str:
    """The new text of a pip-compile file: the header's command, run from the root on a copy."""
    out_rel, in_rel = PIP_COMPILE[name]
    tool = shutil.which("pip-compile", path=os.path.dirname(sys.executable))
    if tool is None:
        raise ValueError("pip-compile is not installed beside this Python (run scripts/lock.sh)")
    copy = os.path.join(work, f"compile-{name}")
    for rel in (out_rel, in_rel, CONSTRAINTS):
        os.makedirs(os.path.dirname(os.path.join(copy, rel)), exist_ok=True)
        shutil.copyfile(os.path.join(ROOT, rel), os.path.join(copy, rel))
    cmd = [tool, "--quiet", "--no-reuse-hashes", *PIP_COMPILE_ARGS, f"--output-file={out_rel}", in_rel]
    if upgrade:
        cmd.insert(1, "--upgrade")
    env = {k: v for k, v in os.environ.items() if k != "CUSTOM_COMPILE_COMMAND"}  # the header names the real command
    done = subprocess.run(cmd, cwd=copy, capture_output=True, text=True, check=False, env=env)
    if done.returncode != 0:
        raise ValueError(f"pip-compile failed for {out_rel}:\n" + done.stderr.strip()[-2000:])
    with open(os.path.join(copy, out_rel), encoding="utf-8") as handle:
        return handle.read()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Regenerate or check the hash-pinned requirements files.")
    parser.add_argument("names", nargs="*", metavar="NAME", help="which files (default: all): " + ", ".join(ORDER))
    parser.add_argument("--check", action="store_true", help="write nothing; exit 1 when a file would change")
    parser.add_argument(
        "--upgrade",
        action="append",
        default=[],
        metavar="NAME",
        help="let this file's own packages move (two-week cooldown); may repeat",
    )
    parser.add_argument("--cache", help="a folder for PyPI's JSON answers (default: a temporary one)")
    args = parser.parse_args(argv)
    unknown = [n for n in args.names + args.upgrade if n not in ORDER]
    if unknown:
        parser.error("unknown name: " + ", ".join(unknown))
    if sys.version_info[:2] != (3, PYTHON_MINOR):
        say(f"run with Python 3.{PYTHON_MINOR} (scripts/lock.sh does): pip resolves for the Python it runs on")
        return 2
    names = [n for n in ORDER if n in (args.names or ORDER) or n in args.upgrade]
    today = datetime.datetime.now(datetime.timezone.utc).date()
    changed, failed = [], []
    with tempfile.TemporaryDirectory(prefix="lock-") as work:
        cache = args.cache or os.path.join(work, "pypi")
        os.makedirs(cache, exist_ok=True)
        pypi = PyPI(cache)
        for name in names:
            rel = RECIPES[name]["file"] if name in RECIPES else PIP_COMPILE[name][0]
            try:
                if name in RECIPES:
                    new = build_hashed(name, pypi, work, name in args.upgrade, today)
                else:
                    new = build_compiled(name, work, name in args.upgrade)
            except (OSError, ValueError) as exc:
                say(f"FAIL: {rel}: {exc}")
                failed.append(rel)
                continue
            if new == read(rel):
                say(f"same: {rel}")
                continue
            changed.append(rel)
            if args.check:
                say(f"DIFFERS: {rel}")
            else:
                with open(os.path.join(ROOT, rel), "w", encoding="utf-8") as handle:
                    handle.write(new)
                say(f"wrote: {rel}")
    if failed:
        return 1
    if args.check and changed:
        say("check failed: run scripts/lock.sh and review the diff")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
