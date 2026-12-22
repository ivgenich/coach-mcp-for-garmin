#!/usr/bin/env python3
"""Name the unit-test modules a change touches, for scripts/ci-local.sh --changed.

    python -B scripts/ci-changed.py [BASE]

Prints one line per test module of the two suites scripts/ci-unittest.py runs (ext/tests/test_*.py and
scripts/tests/test_*.py) and of the eval tests (evals/tests/test_*.py), as a path from the repository root, and on stderr what it did with each changed
file. The change is everything that differs from the merge base of BASE and HEAD: commits, uncommitted edits
and new files that git does not ignore. Without BASE it is the release-candidate branch HEAD comes from
(default_bases()): the rc-* branch, here or on origin, that HEAD has the fewest commits beyond, when that is
fewer than beyond origin/main (else main). A base nothing differs from is not taken by itself: the next one is,
so a run without BASE never passes because it compared a branch with itself.

It prints one more line, "lab", when a file of lab/ or a module of ext/ that the lab imports (also through
other modules) changed: scripts/ci-local.sh then runs the lab's checks.

A quick check before a commit, not CI: the whole set runs with scripts/ci-local.sh and on GitHub.

- a changed test module is itself, and every test that loads it (for its fixtures);
- a changed Python module of ext/, ext/tests/ or scripts/tests/ (also a deleted one) is every test that loads it
  itself, the tests named after it (test_<module>*.py) and the tests that name its file (<module>.py:
  the tests that read modules as text, such as test_plan_text_lint and test_launch). What a file loads is its imports and the names it gives
  importlib.import_module or __import__. Only direct loads count: ext/ is closely tied, and following
  them through other modules selects four tests in five for most changes, slower than the whole run
  in parallel. So a test that reaches the change only through another module is left to the full run;
- any other changed file is every test that names it (its file name; the tests read the scripts, the
  compose files, the Dockerfile, the workflows and the docs by path), else, for a file in a folder
  of a folder (ext/tests/fixtures/...; not ext/tests itself), every test that names that folder;
- a changed module X_part.py whose X.py in the same folder imports it also counts as X (a module split into
  parts behind a facade: launch_logging.py behind launch.py, worker_garmin.py behind worker.py), since
  the tests load the facade;
- a Python file of a package, ext/<pkg>/... or scripts/<pkg>/... (not a test folder), counts as the package
  <pkg>, never as its own base name (checks.py, fill.py, __init__.py are names many files share): the tests
  that load <pkg>, the tests named test_<pkg>*.py and the tests that name <pkg>.py or a path in <pkg>/. A
  package of scripts/ is also every script of scripts/ that imports it: the tests that name that script;
- a changed scripts/<name>.py that another script of scripts/ imports (release_templates.py, which
  release-check.py imports) is also the tests that name each importing script;
- a file under evals/ is the eval tests (evals/tests/test_*.py, run with the evals venv) that load or name it,
  else name its folder, plus the tests of the two suites that name its file; never the folder fallback above
  (evals/tests' name "tests" would pick most of ext/tests). With no eval test found, the note says how to run
  them all;
- a file no test loads or names selects nothing and is listed as such;
- a test module added or removed also selects scripts/tests/test_ci_unittest_parallel.py: its Timings
  tests fail until scripts/ci-unittest-timings.json has a row for every module and none for a gone one.

Standard library only; Python 3.10 or newer. Exit status 0, also when nothing is selected; 2 when git
cannot name the change.
"""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# The test folders of the two suites, and the folders of the Python modules their tests load: the server
# modules in ext/ are tested from ext/tests/.
TESTS = ("ext/tests", "scripts/tests")
# The eval tests: a third suite, run from the repository root with the evals venv (scripts/ci-local.sh).
EVAL_TESTS = "evals/tests"
EVALS_HINT = "python -B -m unittest discover -s evals/tests -t . (the evals venv)"
MODULES = ("ext", *TESTS)
# The line that asks for the lab's checks.
LAB = "lab"
# The folders whose sub-folders are packages (ext/<pkg>/, scripts/<pkg>/), the test folders left out.
PACKAGE_ROOTS = ("ext", "scripts")
# The Timings tests: every test module of the two suites has its row in scripts/ci-unittest-timings.json.
TIMINGS_TEST = "scripts/tests/test_ci_unittest_parallel.py"


def git(*args: str) -> str:
    return subprocess.run(["git", "-C", ROOT, *args], capture_output=True, text=True, check=True).stdout


def default_bases() -> list[str]:
    """The bases to try without BASE, nearest first: the rc-* branch HEAD has the fewest commits beyond, when that
    is fewer than beyond main, then main. The branch checked out is no base of itself; its copy on origin is."""
    refs = git("for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes/origin").split()
    main = "origin/main" if "refs/remotes/origin/main" in refs else "main"
    here = subprocess.run(
        ["git", "-C", ROOT, "symbolic-ref", "-q", "HEAD"], capture_output=True, text=True, check=False
    ).stdout.strip()

    def beyond(ref: str) -> int:
        return int(git("rev-list", "--count", "HEAD", f"^{ref}"))

    rcs = [r for r in refs if re.match(r"refs/(?:heads|remotes/origin)/rc-", r) and r != here]
    nearest = min(((beyond(r), r) for r in rcs), default=None)
    if nearest is None or nearest[0] >= beyond(main):
        return [main]
    return [re.sub(r"^refs/(?:heads|remotes)/", "", nearest[1]), main]


def changed_files(base: str | None) -> tuple[str, list[str], set[str]]:
    """(the merge base's short name, the changed paths, the added ones): commits since it, the working tree,
    new files. Without BASE, the first of default_bases() that something differs from."""
    if base is None:
        found = ("", [], set())
        for candidate in default_bases():
            found = changed_files(candidate)
            if found[1]:
                break
        return found
    point = git("merge-base", base, "HEAD").strip()
    new = git("ls-files", "-z", "--others", "--exclude-standard").split("\0")
    # --no-renames: a renamed file is its old path (gone) and its new one (added), not the new one alone.
    names = git("diff", "--name-only", "--no-renames", "-z", point).split("\0") + new
    added = git("diff", "--name-only", "--no-renames", "-z", "--diff-filter=A", point).split("\0") + new
    return f"{base} ({point[:10]})", sorted({n for n in names if n}), {n for n in added if n}


def named(word: str, text: str) -> bool:
    """WORD stands in TEXT as a name of its own (not inside a longer name)."""
    return re.search(r"(?<![\w.-])" + re.escape(word) + r"(?![\w-])", text) is not None


def loads(text: str, names: set[str]) -> set[str]:
    """The modules of NAMES that a file with this TEXT loads itself: its imports and the constant names it
    gives import_module or __import__. A file that does not parse loads everything (the wide side)."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return set(names)
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.add(node.module.split(".")[0])
        elif (
            isinstance(node, ast.Call)
            and node.args
            and getattr(node.func, "attr", getattr(node.func, "id", "")) in ("import_module", "__import__")
        ):
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                found.add(first.value.split(".")[0])
    return found & names


def module_name(path: str) -> str | None:
    """The module a Python file is, as the tests load it: its own name in a module folder, the package's name
    for a file of a package (ext/<pkg>/..., scripts/<pkg>/...); None for any other file."""
    if not path.endswith(".py"):
        return None
    if os.path.dirname(path) in MODULES:
        return os.path.basename(path)[:-3]
    parts = path.split("/")
    if len(parts) >= 3 and parts[0] in PACKAGE_ROOTS and parts[1] != "tests":
        return parts[1]
    return None


def facades(path: str, sources: dict[str, str]) -> list[str]:
    """The modules X of PATH's folder that PATH (X_part.py) is a part of: X.py exists and imports it."""
    folder, name = os.path.dirname(path), os.path.basename(path)[:-3]
    found = []
    parts = name.split("_")
    for i in range(len(parts) - 1, 0, -1):
        facade = "_".join(parts[:i])
        text = sources.get(f"{folder}/{facade}.py")
        if text is not None and name in loads(text, {name}):
            found.append(facade)
    return found


def _loads_eval(stem: str, text: str) -> bool:
    """TEXT names the eval module STEM; __main__ and __init__ only as an import (every test says __main__)."""
    if stem.startswith("__"):
        return f"import {stem}" in text or f"evals.{stem}" in text
    # A name of its own, or the last part of a dotted import (evals.tests.test_gate, evals.harness.state).
    return named(stem, text) or re.search(r"\." + re.escape(stem) + r"(?![\w-])", text) is not None


def eval_hits(path: str, eval_sources: dict[str, str]) -> set[str]:
    """The eval test modules a changed file under evals/ selects (see the module docstring)."""
    base = os.path.basename(path)
    stem = base[:-3] if base.endswith(".py") else base
    hit = {
        t
        for t, text in eval_sources.items()
        if t == path or base in text or (base.endswith(".py") and _loads_eval(stem, text))
    }
    folder = os.path.basename(os.path.dirname(path))
    if not hit and folder not in ("evals", "tests"):
        hit = {t for t, text in eval_sources.items() if named(folder, text)}
    return hit


def package_hits(
    path: str, tests: list[str], sources: dict[str, str], direct: dict[str, set[str]], scripts: dict[str, str]
) -> set[str]:
    """The tests a changed file of a package selects (see the module docstring)."""
    pkg = module_name(path) or ""
    root = path.split("/")[0]
    names = [pkg, *facades(f"{root}/{pkg}.py", sources)]
    hit = {
        t
        for t in tests
        if any(
            name in direct[t]
            or named(f"test_{name}", os.path.basename(t)[:-3])
            or os.path.basename(t).startswith(f"test_{name}_")
            or named(f"{name}.py", sources[t])
            or re.search(r"(?<![\w.-])" + re.escape(name) + "/", sources[t]) is not None
            for name in names
        )
    }
    # A script that imports the package (scripts/ci-checks.py and scripts/cichecks/): the tests that name it.
    for script, text in scripts.items():
        if pkg in loads(text, {pkg}):
            base = os.path.basename(script)
            hit |= {t for t in tests if named(base, sources[t])}
    return hit


def select(
    changed: list[str],
    sources: dict[str, str],
    added: set[str] | frozenset[str] = frozenset(),
    eval_sources: dict[str, str] | None = None,
    scripts: dict[str, str] | None = None,
) -> tuple[list[str], list[str]]:
    """(the test modules to run, a note per changed file, then one for a test module added or removed).
    SOURCES: {path: text} of every .py file of the module folders (ext/, ext/tests/ and scripts/tests/) and
    of the packages (ext/<pkg>/, scripts/<pkg>/); ADDED: the changed paths that are new; EVAL_SOURCES:
    {path: text} of evals/tests/test_*.py; SCRIPTS: {path: text} of scripts/*.py."""
    eval_sources = eval_sources or {}
    scripts = scripts or {}
    tests = sorted(p for p in sources if os.path.basename(p).startswith("test") and os.path.dirname(p) in TESTS)
    # A deleted module of a module folder or a package is still a module: the tests that load or name it fail.
    gone = {p for p in changed if module_name(p) is not None and p not in sources}
    names = {n for n in map(module_name, [*sources, *gone]) if n is not None}
    direct = {t: loads(sources[t], names) | {os.path.basename(t)[:-3]} for t in tests}
    chosen: set[str] = set()
    notes = []
    for path in changed:
        module = path in sources or path in gone
        if path.startswith("evals/"):
            base = os.path.basename(path)
            hit = {t for t in tests if base in sources[t]} | eval_hits(path, eval_sources)
            chosen |= hit
            notes.append(
                f"{path}: {len(hit)} test module(s)"
                if hit
                else f"{path}: no test names it; the eval tests: {EVALS_HINT}"
            )
            continue
        package = module and os.path.dirname(path) not in MODULES
        if package:
            hit = package_hits(path, tests, sources, direct, scripts)
        elif module:
            hit = set()
            for name in [os.path.basename(path)[:-3], *facades(path, sources)]:
                hit |= {
                    t
                    for t in tests
                    if name in direct[t]
                    or named(f"test_{name}", os.path.basename(t)[:-3])
                    or os.path.basename(t).startswith(f"test_{name}_")
                    or named(f"{name}.py", sources[t])
                }
        else:
            base, folder = os.path.basename(path), os.path.basename(os.path.dirname(path))
            hit = {t for t in tests if base in sources[t]}
            # A module of scripts/ that another script imports (release_templates.py, by release-check.py): the
            # tests that name that script.
            stem = base[:-3] if base.endswith(".py") and os.path.dirname(path) == "scripts" else ""
            for script, text in scripts.items() if stem else ():
                if script != path and stem in loads(text, {stem}):
                    hit |= {t for t in tests if named(os.path.basename(script), sources[t])}
            # A folder inside a folder (fixtures), not a top-level one (ext) or a module folder (ext/tests).
            if not hit and os.path.dirname(os.path.dirname(path)) and os.path.dirname(path) not in MODULES:
                hit = {t for t in tests if named(folder, sources[t])}
        chosen |= hit
        notes.append(
            f"{path}: {len(hit)} test module(s)"
            if hit
            else f"{path}: no test loads or names it"
            if module
            else f"{path}: no test names it"
        )
    # A test module added or removed: its row in the timings file must come or go with it.
    if any(
        os.path.dirname(p) in TESTS
        and os.path.basename(p).startswith("test")
        and p.endswith(".py")
        and (p in added or p not in sources)
        for p in changed
    ):
        chosen.add(TIMINGS_TEST)
        notes.append(f"a test module was added or removed: {TIMINGS_TEST} (its rows in the timings file)")
    return sorted(chosen), notes


def lab_imports(names: set[str], sources: dict[str, str], lab_sources: dict[str, str]) -> set[str]:
    """The modules of NAMES that the lab imports: directly, or through modules of SOURCES (ext/ and the test
    modules the lab borrows). Unlike select(), it follows every import: the bundle holds them all."""
    texts: dict[str, list[str]] = {}
    for path, text in sources.items():
        name = module_name(path)
        if name is not None:
            texts.setdefault(name, []).append(text)
    seen: set[str] = set()
    todo = list(lab_sources.values())
    while todo:
        new = loads(todo.pop(), names) - seen
        seen |= new
        todo += [text for name in new for text in texts.get(name, [])]
    return seen


def lab_changed(changed: list[str], sources: dict[str, str], lab_sources: dict[str, str]) -> bool:
    """A changed path is in lab/, or is (a file of) a module the lab imports, also a deleted one."""
    names = {n for n in map(module_name, [*sources, *changed]) if n is not None}
    seen = lab_imports(names, sources, lab_sources)
    return any(path.startswith("lab/") or module_name(path) in seen for path in changed)


def read_lab() -> dict[str, str]:
    """{path: text} of the lab's Python files that git tracks or would add."""
    found = {}
    listed = git("ls-files", "-z", "--cached", "--others", "--exclude-standard", "lab").split("\0")
    for path in listed:
        full = os.path.join(ROOT, path)
        if path.endswith(".py") and os.path.isfile(full):
            with open(full, encoding="utf-8") as f:
                found[path] = f.read()
    return found


def read_sources() -> dict[str, str]:
    """{path: text} of the .py files of the module folders and of every package (ext/<pkg>/, scripts/<pkg>/)."""
    sources = {}
    for folder in MODULES:
        for name in sorted(os.listdir(os.path.join(ROOT, folder))):
            if name.endswith(".py"):
                with open(os.path.join(ROOT, folder, name), encoding="utf-8") as f:
                    sources[f"{folder}/{name}"] = f.read()
    for root in PACKAGE_ROOTS:
        for pkg in sorted(os.listdir(os.path.join(ROOT, root))):
            if pkg == "tests" or not os.path.isdir(os.path.join(ROOT, root, pkg)):
                continue
            for here, dirs, files in os.walk(os.path.join(ROOT, root, pkg)):
                dirs[:] = sorted(d for d in dirs if d != "__pycache__")
                for name in sorted(files):
                    if name.endswith(".py"):
                        full = os.path.join(here, name)
                        with open(full, encoding="utf-8") as f:
                            sources[os.path.relpath(full, ROOT).replace(os.sep, "/")] = f.read()
    return sources


def read_scripts() -> dict[str, str]:
    """{path: text} of scripts/*.py: a package of scripts/ is tested through the scripts that import it."""
    found = {}
    folder = os.path.join(ROOT, "scripts")
    for name in sorted(os.listdir(folder)):
        if name.endswith(".py"):
            with open(os.path.join(folder, name), encoding="utf-8") as f:
                found[f"scripts/{name}"] = f.read()
    return found


def read_eval_sources() -> dict[str, str]:
    folder = os.path.join(ROOT, EVAL_TESTS)
    found = {}
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        if name.startswith("test") and name.endswith(".py"):
            with open(os.path.join(folder, name), encoding="utf-8") as f:
                found[f"{EVAL_TESTS}/{name}"] = f.read()
    return found


def main(argv: list[str]) -> int:
    if len(argv) > 1 or (argv and argv[0].startswith("-")):
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    try:
        base, changed, added = changed_files(argv[0] if argv else None)
    except (subprocess.CalledProcessError, OSError) as e:
        detail = (getattr(e, "stderr", "") or str(e)).strip().splitlines()[-1:]
        print(f"ci-changed: git cannot name the change: {' '.join(detail)}", file=sys.stderr)
        return 2
    sources = read_sources()
    chosen, notes = select(changed, sources, added, read_eval_sources(), read_scripts())
    print(f"ci-changed: {len(changed)} changed file(s) since {base}; {len(chosen)} test module(s)", file=sys.stderr)
    for note in notes:
        print(f"  {note}", file=sys.stderr)
    if lab_changed(changed, sources, read_lab()):
        print("  the lab, or a module it imports, changed: its checks", file=sys.stderr)
        chosen.append(LAB)
    print("\n".join(chosen), end="\n" if chosen else "")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
