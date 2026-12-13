"""complexity and mypy-loose: the ruff size ratchet, and mypy on the code outside mypy.ini's strict list."""

from __future__ import annotations

import configparser
import json
import os
import re
import shutil
import subprocess
import tempfile

from cichecks.common import (
    ROOT,
    finish,
    git_files,
    read,
    say,
)


RUFF_TOML = os.path.join(ROOT, "ruff.toml")
RATCHET = os.path.join(ROOT, "ruff-ratchet.json")
# The two size rules, and the setting of ruff.toml that holds each one's limit for every other file.
SIZE_RULES = {"C901": "max-complexity", "PLR0915": "max-statements"}
# The repository's ceiling: no function of a listed file may pass it (every other file keeps ruff.toml's
# lower limits). The largest values in the repository, measured 5 Dec 2026 with ruff 0.17.6: C901 67
# (ext/plan_engine/checks.py's _invariant_problems) and PLR0915 215 (ext/plan_multi/build.py's _build_combined; 73 / 233
# when the limits came in, 1 Dec 2026). Lower a value when the largest function shrinks (the check says
# so), never raise it. It was ruff-ceiling.toml, a second ruff run, until 1.2.4.
SIZE_CEILING = {"C901": 67, "PLR0915": 215}
# (file, rule) pairs the ceiling leaves out: check_plan, a test's one long list of plan checks (C901 81). It
# is a test, so it is not what the ceiling protects; its statements stay capped.
CEILING_EXEMPT = frozenset({("ext/tests/test_deep_engine_matrix.py", "C901")})


def size_exempt(ruff_toml: str) -> dict[str, list[str]]:
    """{file: the size rules ruff.toml's per-file-ignores lift for it}, for the entries that name one file."""
    body = ruff_toml.split("[lint.per-file-ignores]", 1)
    found = {}
    for line in (body[1] if len(body) == 2 else "").splitlines():
        if line.startswith("["):
            break
        m = re.match(r'^"([^"*?\[]+)"\s*=\s*\[([^\]]*)\]', line)
        rules = [r for r in re.findall(r'"(\w+)"', m.group(2)) if r in SIZE_RULES] if m else []
        if rules:
            found[m.group(1)] = sorted(rules)
    return found


def size_limits(ruff_toml: str) -> dict[str, int]:
    """{rule: ruff.toml's limit for the files not on the list}."""
    return {
        rule: int(m.group(1))
        for rule, key in SIZE_RULES.items()
        if (m := re.search(r"(?m)^" + re.escape(key) + r"\s*=\s*(\d+)\s*$", ruff_toml))
    }


def size_measured(ruff_json: str, root: str) -> dict[str, dict[str, int]]:
    """{file: {rule: the largest value of any function}} from ruff's JSON output of a run with both limits
    at 0 (every function is then reported: "... (N > 0)")."""
    worst: dict[str, dict[str, int]] = {}
    for entry in json.loads(ruff_json):
        m = re.search(r"\((\d+) > 0\)", entry.get("message") or "")
        if entry.get("code") in SIZE_RULES and m:
            rel = os.path.relpath(entry["filename"], root).replace(os.sep, "/")
            rules = worst.setdefault(rel, {})
            rules[entry["code"]] = max(rules.get(entry["code"], 0), int(m.group(1)))
    return worst


def ratchet_problems(
    exempt: dict,
    recorded: dict,
    measured: dict,
    limits: dict,
    ceiling: dict | None = None,
    ceiling_exempt: frozenset = CEILING_EXEMPT,
) -> tuple[list[str], list[str]]:
    """(problems, notes) of the size ratchet: EXEMPT from ruff.toml, RECORDED from ruff-ratchet.json,
    MEASURED now, CEILING the repository's (SIZE_CEILING; CEILING_EXEMPT leaves (file, rule) pairs out).
    A problem: the two lists differ, a file's largest value is above the recorded one, or a recorded or
    measured value is over the ceiling. A note: a value went down (record it), a file now fits ruff.toml's
    limit (take it off the list), or the largest value is below the ceiling (lower the ceiling)."""
    problems, notes = [], []
    how = "python -B scripts/ci-checks.py complexity --update"
    ceiling = SIZE_CEILING if ceiling is None else ceiling
    largest: dict[str, int] = {}
    for rel in sorted(set(exempt) | set(recorded)):
        want, have = exempt.get(rel, []), recorded.get(rel)
        if not isinstance(have, dict) or sorted(have) != want:
            problems.append(
                f"{rel}: ruff.toml lifts {', '.join(want) or 'no size rule'} for it, but ruff-ratchet.json "
                f"records {', '.join(sorted(have)) if isinstance(have, dict) and have else 'nothing'}; "
                f"make them agree ({how})"
            )
            continue
        for rule in want:
            now, was = measured.get(rel, {}).get(rule), have[rule]
            if (rel, rule) not in ceiling_exempt and rule in ceiling:
                over = [v for v in (was, now) if isinstance(v, int) and not isinstance(v, bool) and v > ceiling[rule]]
                if over:
                    problems.append(
                        f"{rel}: {rule} {max(over)} is over the repository's ceiling ({ceiling[rule]}, "
                        "SIZE_CEILING in scripts/cichecks/sizes.py). Split the function; never raise the "
                        "ceiling"
                    )
                if isinstance(now, int):
                    largest[rule] = max(largest.get(rule, 0), now)
            if now is None:
                problems.append(
                    f"{rel}: ruff measured no {rule} value (is the file gone? take it off ruff.toml's "
                    "list and the table)"
                )
            elif not isinstance(was, int) or isinstance(was, bool) or now > was:
                problems.append(
                    f"{rel}: {rule} {now}, recorded {was}: its largest function grew. Split it; a listed "
                    "file may shrink, never grow"
                )
            elif now <= limits.get(rule, -1):
                notes.append(
                    f"{rel}: {rule} {now} fits ruff.toml's limit ({limits[rule]}): take the rule off its "
                    f"line in ruff.toml, then {how}"
                )
            elif now < was:
                notes.append(f"{rel}: {rule} {now}, recorded {was}: lower the record ({how})")
    for rule, top in sorted(largest.items()):
        if top < ceiling[rule]:
            notes.append(
                f"the largest {rule} is {top}, under the ceiling ({ceiling[rule]}): lower SIZE_CEILING's "
                f"{rule} to {top} in scripts/cichecks/sizes.py"
            )
    return problems, notes


def cmd_complexity(args) -> int:
    try:
        ruff_toml = read(RUFF_TOML)
    except OSError as e:
        return finish("complexity", [f"cannot read ruff.toml: {e}"])
    exempt, limits = size_exempt(ruff_toml), size_limits(ruff_toml)
    if not exempt or sorted(limits) != sorted(SIZE_RULES):
        return finish("complexity", ["cannot read the size limits or the list of files over them from ruff.toml"])
    ruff = args.ruff or os.environ.get("RUFF") or shutil.which("ruff")
    if not ruff:
        return finish("complexity", ["no ruff: install it (.github/ci-requirements.txt), or pass --ruff PATH"])
    present = [rel for rel in sorted(exempt) if os.path.isfile(os.path.join(ROOT, rel))]
    # --isolated: no ruff.toml, so no per-file ignore hides a function; both limits at 0 report every one.
    try:
        r = subprocess.run(
            [
                ruff,
                "check",
                "--no-cache",
                "--isolated",
                "--output-format",
                "json",
                "--exit-zero",
                "--select",
                ",".join(SIZE_RULES),
                "--config",
                "lint.mccabe.max-complexity = 0",
                "--config",
                "lint.pylint.max-statements = 0",
                *present,
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as e:
        return finish("complexity", [f"cannot run {ruff}: {e.strerror or e}"])
    try:
        measured = size_measured(r.stdout, ROOT) if r.returncode == 0 else None
    except (ValueError, KeyError, TypeError, AttributeError):
        measured = None
    if measured is None:
        return finish("complexity", ["ruff did not answer as expected: " + " ".join(r.stderr.split())[:300]])
    if args.update:
        table = {
            rel: {rule: measured[rel][rule] for rule in rules}
            for rel, rules in sorted(exempt.items())
            if all(rule in measured.get(rel, {}) for rule in rules)
        }
        with open(RATCHET, "w", encoding="utf-8") as f:
            json.dump(table, f, indent=1)
            f.write("\n")
        say(f"complexity: wrote {len(table)} files to ruff-ratchet.json; read the diff (a number goes down, never up)")
    try:
        recorded = json.loads(read(RATCHET))
    except (OSError, ValueError) as e:
        return finish("complexity", [f"cannot read ruff-ratchet.json: {e}"])
    if not isinstance(recorded, dict):
        return finish("complexity", ["ruff-ratchet.json must be an object: {file: {rule: value}}"])
    problems, notes = ratchet_problems(exempt, recorded, measured, limits)
    for note in notes:
        say(f"complexity: note: {note}")
    say(f"complexity: {len(exempt)} files over ruff.toml's size limits, each checked against its recorded values")
    return finish("complexity", problems)


MYPY_INI = os.path.join(ROOT, "mypy.ini")
# The trees the loose pass covers: every Python file there that is not a test (test_*.py, or under a tests/
# folder) and not in mypy.ini's strict `files` list. scripts/ is not covered yet.
MYPY_LOOSE_TREES = ("ext/", "evals/", "lab/")
# The loose pass: the bodies of unannotated functions are checked too (check_untyped_defs), nothing has to
# be annotated. Like mypy.ini it finds the ext modules by name (evals and lab import them so) and follows
# every other import silently; its python_version is mypy.ini's (mypy_loose_config), so the two never differ.
# no_site_packages: the installed packages (upstream, mcp, the eval and lab packages) are never read, so the
# result is the same in CI's lint venv and in a full one; they are Any. No warn_unused_ignores: an ignore a
# strict check needs (no-any-return), or one for a missing import (lab's training packages), is unused here.
# cache_dir: nothing is written into the repository.
MYPY_LOOSE_CONFIG = """[mypy]
python_version = {python_version}
mypy_path = ext
check_untyped_defs = True
ignore_missing_imports = True
follow_imports = silent
no_site_packages = True
warn_redundant_casts = True
cache_dir = /dev/null
"""


def mypy_strict_files(mypy_ini: str) -> list[str]:
    """The `files` of mypy.ini's [mypy] section: the modules the strict check covers."""
    parser = configparser.ConfigParser()
    parser.read_string(mypy_ini)
    files = parser.get("mypy", "files", fallback="")
    return [f.strip() for f in files.replace("\n", ",").split(",") if f.strip()]


def mypy_loose_config(mypy_ini: str) -> str:
    """MYPY_LOOSE_CONFIG with mypy.ini's python_version; ValueError when mypy.ini sets none."""
    parser = configparser.ConfigParser()
    parser.read_string(mypy_ini)
    version = parser.get("mypy", "python_version", fallback="").strip()
    if not re.fullmatch(r"3\.\d+", version):
        raise ValueError(f"mypy.ini's python_version is {version or 'not set'}, not 3.N")
    return MYPY_LOOSE_CONFIG.format(python_version=version)


def mypy_loose_files(tracked: list[str], strict: list[str]) -> list[str]:
    """The files the loose pass checks: the Python files of MYPY_LOOSE_TREES that are no test and not in the
    strict list. So every module there is checked by one of the two, never by neither or both."""
    skip = set(strict)
    out = []
    for rel in tracked:
        parts = rel.split("/")
        if not rel.endswith(".py") or not rel.startswith(MYPY_LOOSE_TREES) or rel in skip:
            continue
        if parts[-1].startswith("test_") or "tests" in parts[:-1]:
            continue
        out.append(rel)
    return sorted(out)


def cmd_mypy_loose(args) -> int:
    try:
        ini = read(MYPY_INI)
        strict = mypy_strict_files(ini)
        config_text = mypy_loose_config(ini)
    except (OSError, configparser.Error, ValueError) as e:
        return finish("mypy-loose", [f"cannot read mypy.ini's files list and python_version: {e}"])
    if not strict:
        return finish("mypy-loose", ["mypy.ini lists no files: the strict list is the loose pass's complement"])
    missing = [rel for rel in strict if not os.path.isfile(os.path.join(ROOT, rel))]
    if missing:
        return finish("mypy-loose", [f"mypy.ini lists {rel}, which does not exist" for rel in missing])
    files = [rel for rel in mypy_loose_files(git_files(), strict) if os.path.isfile(os.path.join(ROOT, rel))]
    mypy = args.mypy or os.environ.get("MYPY") or shutil.which("mypy")
    if not mypy:
        return finish("mypy-loose", ["no mypy: install it (.github/ci-requirements.txt), or pass --mypy PATH"])
    with tempfile.TemporaryDirectory(prefix="mypy-loose-") as tmp:
        config = os.path.join(tmp, "mypy-loose.ini")
        with open(config, "w", encoding="utf-8") as f:
            f.write(config_text)
        try:
            r = subprocess.run(
                [mypy, "--config-file", config, *files], cwd=ROOT, capture_output=True, text=True, check=False
            )
        except OSError as e:
            return finish("mypy-loose", [f"cannot run {mypy}: {e.strerror or e}"])
    errors = [line for line in r.stdout.splitlines() if ": error:" in line]
    for line in r.stdout.splitlines():
        if ": error:" in line or ": note:" in line:
            print(line, flush=True)
    say(
        f"mypy-loose: {len(files)} files of {', '.join(t.rstrip('/') for t in MYPY_LOOSE_TREES)} outside "
        f"mypy.ini's strict list, checked with check_untyped_defs"
    )
    problems = [f"{len(errors)} mypy error(s), listed above"] if errors else []
    if r.returncode not in (0, 1) or (r.returncode == 1 and not errors):
        problems.append("mypy did not answer as expected: " + " ".join((r.stderr or r.stdout).split())[:300])
    if problems and not args.report:
        return finish("mypy-loose", problems)
    for p in problems:
        say(f"mypy-loose: report only: {p}")
    return finish("mypy-loose", [])
