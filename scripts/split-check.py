#!/usr/bin/env python3
"""Proof that a split moved code and changed nothing else (CONTRIBUTING.md, "Splitting a module").

    python -B scripts/split-check.py moves BASE [--rev REV] [--each]
    python -B scripts/split-check.py test-ids --save FILE | --compare FILE   [--rev REV] [--python PY]
    python -B scripts/split-check.py served   --save FILE | --compare FILE   [--rev REV] [--python PY]
    python -B scripts/split-check.py modules  --save FILE | --compare FILE   [--rev REV] [--python PY]

moves: every top-level statement of a Python file that changed between BASE and the working tree (or REV)
still exists with an identical AST (ast.dump, positions left out) in the same file or another one. Imports
(also under if or try), docstrings, __all__ and plain aliases (name = other.name) are free. A definition whose name is
still there with another AST is "changed", one that is nowhere is "lost": either fails. New statements are
listed as notes. --each checks every commit of BASE..HEAD whose subject starts "Move:" against its parent,
and there a new statement fails too: a move commit holds moved code, imports and re-exports only; a range
with no "Move:" commit fails, since nothing was checked. The limit of the proof: statements are matched as a
multiset over all changed files, so a deleted definition counts as moved when an identical statement appears
anywhere (a small helper such as read() that two files define alike), the report may then name the wrong
pair, and the order of top-level statements is not compared.

test-ids: the test ids that load-only discovery finds in ext/tests, scripts/tests and evals/tests, as each
suite's CI step loads them (ext/tests and scripts/tests with the history venv, evals/tests with the evals
venv). Any module that does not import fails. --compare: per suite the multiset of Class.test ids is the
same (none lost, none doubled); a test that moved to another module is listed.

served: the real server over the eval harness's fake Garmin (evals/harness), in a few fixed worlds: each
world's tools/list (names, descriptions, input schemas, in order) and instructions, and the answers of a
fixed set of tool calls (plan_assess, plan_preview and plan_get on the golden plans' inputs, get_daily_status,
get_weekly_status, analyze_activity, get_metric_trend, log_checkin and its read-back, search_history,
find_similar_weeks, get_course_profile, compare_periods, plan_review_week), random ids masked. --compare: everything identical.

modules: every exception class of ext/ (module.QualName, what log_privacy writes in a log line) after
importing every module of ext/. --compare: the same set.

--rev REV runs test-ids, served or modules on REV's files (git archive into a temporary folder) with this
script's code: `--rev rc-1.4.3 --save before.json` on the base, then `--compare before.json` on the branch.
--python picks the interpreter (default: the venvs of scripts/ci-local.sh --setup in $CI_CACHE, else
~/.cache/coach-mcp-ci). Standard library only in the parent; Python 3.10 or newer. Exit status 0 when the
check passes, 1 when it fails, 2 when it cannot run.
"""

from __future__ import annotations

import argparse
import ast
import collections
import contextlib
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SELF = os.path.abspath(__file__)
CACHE = os.environ.get("CI_CACHE") or os.path.expanduser("~/.cache/coach-mcp-ci")
# The interpreter each child runs with, first one found: (venvs).
VENVS = {"history": ("venv-history", "venv-full"), "evals": ("venv-evals",)}
# name: (folder discovery starts in, its top-level folder, working directory first on sys.path, venv kind), as
# CI loads them (ci-unittest.py's SUITES; ci-eval-tests.py runs evals/tests from the root as a package).
SUITES = {
    "ext/tests": ("ext/tests", "ext/tests", "ext", "history"),
    "scripts/tests": ("scripts/tests", "scripts/tests", ".", "history"),
    "evals/tests": ("evals/tests", ".", ".", "evals"),
}


class CannotRun(Exception):
    """The check cannot run (git, a venv, a child process)."""


def say(msg: str) -> None:
    print(f"split-check: {msg}", flush=True)


# ---------------------------------------------------------------- moves


def git(*args: str) -> str:
    p = subprocess.run(["git", "-C", ROOT, *args], capture_output=True, text=True, check=False)
    if p.returncode:
        raise CannotRun(f"git {' '.join(args)}: {p.stderr.strip()}")
    return p.stdout


def _free(stmt: ast.stmt) -> bool:
    """An import (also under if/try, as `if TYPE_CHECKING:`), __all__, or a plain alias: free to add or drop."""
    if isinstance(stmt, (ast.Import, ast.ImportFrom, ast.Pass)):
        return True
    if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
        return True  # a docstring
    if isinstance(stmt, (ast.If, ast.Try)):
        inner = [*stmt.body, *stmt.orelse, *getattr(stmt, "finalbody", [])]
        inner += [s for h in getattr(stmt, "handlers", []) for s in h.body]
        return all(_free(s) for s in inner)
    if isinstance(stmt, ast.Assign) and all(isinstance(t, ast.Name) for t in stmt.targets):
        if any(t.id == "__all__" for t in stmt.targets):  # type: ignore[attr-defined]
            return True
        return isinstance(stmt.value, (ast.Name, ast.Attribute)) and _dotted(stmt.value)
    return False


def _dotted(node: ast.expr) -> bool:
    while isinstance(node, ast.Attribute):
        node = node.value
    return isinstance(node, ast.Name)


def _key(stmt: ast.stmt) -> str | None:
    """The name a top-level statement defines (a def, a class, an assignment to names), else None."""
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return stmt.name
    if isinstance(stmt, ast.Assign) and all(isinstance(t, ast.Name) for t in stmt.targets):
        return ",".join(t.id for t in stmt.targets)  # type: ignore[attr-defined]
    if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
        return stmt.target.id
    return None


Item = collections.namedtuple("Item", "path key dump stmt")


def statements(path: str, text: str | None) -> list[Item]:
    """The top-level statements of a file that are not free."""
    if text is None:
        return []
    try:
        tree = ast.parse(text, filename=path)
    except SyntaxError as e:
        raise CannotRun(f"{path}: does not parse: {e}") from None
    return [Item(path, _key(s), ast.dump(s), s) for s in tree.body if not _free(s)]


def changed_python(base: str, rev: str | None) -> list[str]:
    names = git("diff", "--name-only", "--no-renames", "-z", base, *([rev] if rev else [])).split("\0")
    if rev is None:
        names += git("ls-files", "-z", "--others", "--exclude-standard").split("\0")
    return sorted({n for n in names if n.endswith(".py")})


def read_at(rev: str | None, path: str) -> str | None:
    """PATH's text at REV (None: the working tree); None when it does not exist there."""
    if rev is None:
        full = os.path.join(ROOT, path)
        if not os.path.isfile(full):
            return None
        with open(full, encoding="utf-8") as f:
            return f.read()
    p = subprocess.run(["git", "-C", ROOT, "show", f"{rev}:{path}"], capture_output=True, check=False)
    return p.stdout.decode("utf-8") if p.returncode == 0 else None


def compare_moves(old: list[Item], new: list[Item]) -> dict[str, list[str]]:
    """{"moved", "changed", "lost", "new"}: one line each, from the statements before and after."""
    have = collections.Counter(i.dump for i in new)
    had = collections.Counter(i.dump for i in old)
    where_new = collections.defaultdict(list)
    for i in new:
        where_new[i.dump].append(i.path)
    out: dict[str, list[str]] = {"moved": [], "changed": [], "lost": [], "new": []}
    gone = []
    for i in old:
        if have[i.dump] > 0:
            have[i.dump] -= 1
            if i.path not in where_new[i.dump]:
                out["moved"].append(f"{i.key or 'statement'} ({i.stmt.lineno}): {i.path} -> {where_new[i.dump][0]}")
        else:
            gone.append(i)
    added = []
    for i in new:
        if had[i.dump] > 0:
            had[i.dump] -= 1
        else:
            added.append(i)
    by_key = collections.defaultdict(list)
    for i in added:
        by_key[i.key].append(i)
    for i in gone:
        twin = by_key.get(i.key) if i.key else None
        if twin:
            other = twin.pop(0)
            added.remove(other)
            diff = difflib.unified_diff(
                ast.unparse(i.stmt).splitlines(), ast.unparse(other.stmt).splitlines(), "before", "after", lineterm=""
            )
            detail = "\n      ".join(list(diff)[2:14])
            out["changed"].append(
                f"{i.key}: {i.path}:{i.stmt.lineno} -> {other.path}:{other.stmt.lineno}\n      {detail}"
            )
        else:
            out["lost"].append(f"{i.key or ast.unparse(i.stmt).splitlines()[0][:70]}: {i.path}:{i.stmt.lineno}")
    out["new"] = [f"{i.key or ast.unparse(i.stmt).splitlines()[0][:70]}: {i.path}:{i.stmt.lineno}" for i in added]
    return out


def check_range(base: str, rev: str | None) -> dict[str, list[str]]:
    paths = changed_python(base, rev)
    old = [i for p in paths for i in statements(p, read_at(base, p))]
    new = [i for p in paths for i in statements(p, read_at(rev, p))]
    return compare_moves(old, new)


def report_moves(label: str, out: dict[str, list[str]], strict_new: bool) -> bool:
    bad = out["changed"] or out["lost"] or (strict_new and out["new"])
    say(
        f"moves {label}: {len(out['moved'])} moved, {len(out['changed'])} changed, {len(out['lost'])} lost, "
        f"{len(out['new'])} new" + (" FAIL" if bad else " PASS")
    )
    for kind in ("changed", "lost", "new", "moved"):
        for line in out[kind]:
            say(f"  {kind}: {line}")
    return not bad


def cmd_moves(args: argparse.Namespace) -> int:
    git("rev-parse", "--verify", "-q", f"{args.base}^{{commit}}")
    if not args.each:
        return 0 if report_moves(f"{args.base}..{args.rev or 'tree'}", check_range(args.base, args.rev), False) else 1
    log = git("log", "--reverse", "--format=%H%x00%s", f"{args.base}..{args.rev or 'HEAD'}")
    ok, seen = True, 0
    for line in log.splitlines():
        sha, subject = line.split("\0", 1)
        if subject.startswith("Move:"):
            seen += 1
            ok &= report_moves(f"{sha[:10]} {subject[:60]}", check_range(f"{sha}^", sha), True)
    if not seen:
        say(f'moves --each: no commit of {args.base}..{args.rev or "HEAD"} starts "Move:": nothing checked, FAIL')
        return 1
    say(f"moves --each: {seen} Move: commit(s)" + ("" if ok else ", FAIL"))
    return 0 if ok else 1


# ---------------------------------------------------------------- the children's set-up


def interpreter(kind: str, given: str | None) -> str:
    if given:
        return given
    for venv in VENVS[kind]:
        py = os.path.join(CACHE, venv, "bin", "python")
        if os.access(py, os.X_OK):
            return py
    raise CannotRun(f"no {' or '.join(VENVS[kind])} in {CACHE}: run scripts/ci-local.sh --setup, or give --python")


@contextlib.contextmanager
def tree(rev: str | None) -> Iterator[str]:
    """The folder to check: this checkout, or REV's files exported to a temporary folder."""
    if rev is None:
        yield ROOT
        return
    work = tempfile.mkdtemp(prefix="split-check-")
    try:
        archive = subprocess.run(["git", "-C", ROOT, "archive", rev], capture_output=True, check=False)
        if archive.returncode:
            raise CannotRun(f"git archive {rev}: {archive.stderr.decode(errors='replace').strip()}")
        subprocess.run(["tar", "-x", "-C", work], input=archive.stdout, check=True)
        yield work
    finally:
        shutil.rmtree(work, ignore_errors=True)


def child(py: str, root: str, *args: str) -> dict:
    """Run this script's hidden subcommand in PY on ROOT's files; its JSON answer."""
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "TMPDIR", "CI_CACHE")}
    env.update(SPLIT_CHECK_ROOT=root, PYTHONHASHSEED="0", PYTHONDONTWRITEBYTECODE="1")
    p = subprocess.run([py, "-B", SELF, *args], capture_output=True, text=True, check=False, env=env, cwd=root)
    if p.returncode:
        tail = "\n".join((p.stderr or p.stdout).strip().splitlines()[-15:])
        raise CannotRun(f"{' '.join(args)} with {py} failed:\n{tail}")
    return json.loads(p.stdout.strip().splitlines()[-1])


def save_or_compare(args: argparse.Namespace, kind: str, data: dict, compare) -> int:
    data = {"kind": kind, **data}
    if args.save:
        with open(args.save, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, sort_keys=True)
            f.write("\n")
        say(f"{kind}: saved to {args.save}")
        return 0
    with open(args.compare, encoding="utf-8") as f:
        before = json.load(f)
    if before.get("kind") != kind:
        raise CannotRun(f"{args.compare} is a {before.get('kind')!r} snapshot, not {kind!r}")
    problems = compare(before, data)
    for line in problems:
        say(f"  {line}")
    say(f"{kind}: {'FAIL, ' + str(len(problems)) + ' difference(s)' if problems else 'PASS, identical'}")
    return 1 if problems else 0


# ---------------------------------------------------------------- test-ids


def collect_ids(suite: str) -> dict:
    """Child: load SUITE without running it; {"ids": [[module, Class.test]], "errors": [...]}."""
    import unittest

    start, top, cwd, _kind = SUITES[suite]
    root = os.environ["SPLIT_CHECK_ROOT"]
    os.chdir(os.path.join(root, cwd))
    sys.path.insert(0, os.getcwd())
    loader = unittest.TestLoader()
    found = loader.discover(
        start_dir=os.path.join(root, start), top_level_dir=os.path.normpath(os.path.join(root, top))
    )
    ids, errors = [], list(loader.errors)

    def walk(s):
        for t in s:
            if isinstance(t, unittest.TestSuite):
                walk(t)
            elif type(t).__name__ == "_FailedTest":
                errors.append(f"{t.id()}: {str(getattr(t, '_exception', ''))[:300]}")
            else:
                module, _, rest = t.id().partition(".")
                if suite == "evals/tests":  # evals.tests.test_x.Class.test
                    module, rest = ".".join(t.id().split(".")[:3]), ".".join(t.id().split(".")[3:])
                ids.append([module, rest])

    walk(found)
    return {"ids": sorted(ids), "errors": errors}


def cmd_test_ids(args: argparse.Namespace) -> int:
    data: dict = {"suites": {}}
    bad = []
    with tree(args.rev) as root:
        for suite, (start, _top, _cwd, kind) in SUITES.items():
            if not os.path.isdir(os.path.join(root, start)):
                continue
            got = child(interpreter(kind, args.python if kind == "history" else None), root, "_ids", suite)
            data["suites"][suite] = got["ids"]
            bad += [f"{suite}: does not load: {e.splitlines()[0][:200]}" for e in got["errors"]]
            say(f"test-ids: {suite}: {len(got['ids'])} tests, {len(got['errors'])} load error(s)")
    for line in bad:
        say(line)
    if bad:
        say("test-ids: FAIL, a module does not import (fix it, or use the venv CI uses)")
        return 1
    return save_or_compare(args, "test-ids", data, compare_ids)


def compare_ids(before: dict, after: dict) -> list[str]:
    out = []
    for suite in sorted(set(before["suites"]) | set(after["suites"])):
        old = collections.Counter(rest for _m, rest in before["suites"].get(suite, []))
        new = collections.Counter(rest for _m, rest in after["suites"].get(suite, []))
        for rest in sorted(old - new):
            out.append(f"{suite}: lost {rest} x{(old - new)[rest]}")
        for rest in sorted(new - old):
            out.append(f"{suite}: new or doubled {rest} x{(new - old)[rest]}")
        moved = collections.Counter(map(tuple, before["suites"].get(suite, []))) - collections.Counter(
            map(tuple, after["suites"].get(suite, []))
        )
        landed = {rest: m for m, rest in after["suites"].get(suite, [])}
        n = sum(1 for (_m, rest) in moved if rest in landed and old[rest] == new[rest])
        if n:
            say(f"test-ids: {suite}: {n} test(s) moved to another module (same Class.test): fine")
    return out


# ---------------------------------------------------------------- served


def cmd_served(args: argparse.Namespace) -> int:
    with tree(args.rev) as root:
        data = child(interpreter("history", args.python), root, "_served")
    say(f"served: {len(data['tools'])} world(s), {len(data['answers'])} answer(s)")
    return save_or_compare(args, "served", data, compare_served)


def compare_served(before: dict, after: dict) -> list[str]:
    out = []
    for world in sorted(set(before["tools"]) | set(after["tools"])):
        old, new = before["tools"].get(world), after["tools"].get(world)
        if old == new:
            continue
        if old is None or new is None:
            out.append(f"tools/list {world}: {'gone' if new is None else 'new'}")
            continue
        names_old, names_new = [t["name"] for t in old], [t["name"] for t in new]
        if names_old != names_new:
            out.append(f"tools/list {world}: names or order changed: {_diff_line(names_old, names_new)}")
        for a in old:
            b = next((t for t in new if t["name"] == a["name"]), None)
            if b is not None and a != b:
                keys = [k for k in a if a.get(k) != b.get(k)]
                out.append(f"tools/list {world}: {a['name']}: {', '.join(keys)} changed")
    for world in sorted(set(before["instructions"]) | set(after["instructions"])):
        if before["instructions"].get(world) != after["instructions"].get(world):
            out.append(f"instructions {world}: changed")
    for key in sorted(set(before["answers"]) | set(after["answers"])):
        old, new = before["answers"].get(key), after["answers"].get(key)
        if old is None or new is None or old["sha256"] != new["sha256"]:
            detail = "" if old is None or new is None else _first_difference(old["text"], new["text"])
            out.append(f"answer {key}: {'gone' if new is None else 'new' if old is None else 'differs'}{detail}")
    return out


def _diff_line(a: list[str], b: list[str]) -> str:
    return f"-{sorted(set(a) - set(b))} +{sorted(set(b) - set(a))}" if set(a) != set(b) else "same names, new order"


def _first_difference(a: str, b: str) -> str:
    n = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    return f" at character {n}: {a[max(0, n - 40) : n + 40]!r} -> {b[max(0, n - 40) : n + 40]!r}"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# What changes run to run: plan ids and tokens (hex), UUIDs, the commit token and its expiry (wall clock), a
# source's fetch time in ms.
MASKS = (
    (re.compile(r'"ms":\s*\d+'), '"ms":0'),
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"), "<uuid>"),
    (re.compile(r"\b[0-9a-f]{32,64}\b"), "<hex>"),
    (re.compile(r'("(?:token|commit_token)":\s*")[^"]+"'), r'\1<token>"'),
    (re.compile(r'("expires_at":\s*")[^"]+"'), r'\1<wall clock>"'),
)


def mask(text: str) -> str:
    for pattern, repl in MASKS:
        text = pattern.sub(repl, text)
    return text


def served_snapshot() -> dict:
    """Child: run the served worlds (split_served.WORLDS) over the harness; tools, instructions, answers."""
    root = os.environ["SPLIT_CHECK_ROOT"]
    sys.path.insert(0, root)
    sys.path.insert(0, os.path.dirname(SELF))
    import split_served

    return split_served.snapshot(root, mask, sha)


# ---------------------------------------------------------------- modules


def ext_module_names(ext: str) -> list[str]:
    """Every importable module of ext/: its files and its packages with their submodules, tests left out."""
    names = []
    for entry in sorted(os.listdir(ext)):
        full = os.path.join(ext, entry)
        if entry.endswith(".py"):
            names.append(entry[:-3])
        elif entry != "tests" and os.path.isfile(os.path.join(full, "__init__.py")):
            for here, dirs, files in os.walk(full):
                dirs[:] = sorted(d for d in dirs if d != "__pycache__")
                package = os.path.relpath(here, ext).replace(os.sep, ".")
                for name in sorted(files):
                    if name.endswith(".py"):
                        names.append(package if name == "__init__.py" else f"{package}.{name[:-3]}")
    return names


def exception_classes() -> dict:
    """Child: import every ext/ module as launch.py does; every exception class defined in ext/."""
    import importlib

    ext = os.path.join(os.environ["SPLIT_CHECK_ROOT"], "ext")
    sys.path.insert(0, ext)
    import mcp2_compat

    mcp2_compat.register_finder()
    errors, loaded = [], []
    names = ext_module_names(ext)
    for name in names:
        try:
            loaded.append(importlib.import_module(name))
        except BaseException as e:  # noqa: BLE001 - a module that cannot import is reported, not fatal here
            errors.append(f"{name}: {type(e).__name__}: {str(e)[:200]}")
    return {"classes": sorted(ext_exceptions(ext, loaded)), "import_errors": errors, "modules": len(names)}


def ext_exceptions(ext: str, loaded: list) -> set[str]:
    """module.QualName of every exception class defined in ext/: its module's file is in ext/, or (a class that
    keeps the name of a module a split took away, for its log lines) its module is not loaded and an ext/ module
    holds it."""
    found = set()
    todo = [BaseException]
    while todo:
        cls = todo.pop()
        todo.extend(cls.__subclasses__())
        module = sys.modules.get(cls.__module__)
        path = os.path.abspath(getattr(module, "__file__", "") or "")
        if path.startswith(ext + os.sep) and "<locals>" not in cls.__qualname__:
            found.add(f"{cls.__module__}.{cls.__qualname__}")
    for module in loaded:
        for value in vars(module).values():
            if (
                isinstance(value, type)
                and issubclass(value, BaseException)
                and value.__module__ not in sys.modules
                and "<locals>" not in value.__qualname__
            ):
                found.add(f"{value.__module__}.{value.__qualname__}")
    return found


def cmd_modules(args: argparse.Namespace) -> int:
    with tree(args.rev) as root:
        data = child(interpreter("history", args.python), root, "_modules")
    for line in data["import_errors"]:
        say(f"modules: does not import: {line}")
    say(f"modules: {data['modules']} module(s), {len(data['classes'])} exception class(es)")
    if data["import_errors"]:
        return 1
    return save_or_compare(args, "modules", data, compare_modules)


def compare_modules(before: dict, after: dict) -> list[str]:
    old, new = set(before["classes"]), set(after["classes"])
    out = []
    by_name = {c.rsplit(".", 1)[-1]: c for c in new - old}
    for c in sorted(old - new):
        twin = by_name.pop(c.rsplit(".", 1)[-1], None)
        out.append(f"{c} is now {twin} (log lines name it)" if twin else f"{c} is gone")
    out += [f"{c} is new" for c in sorted(by_name.values())]
    return out


# ---------------------------------------------------------------- command line


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="split-check.py", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("moves", help="every moved top-level statement has an identical AST")
    m.add_argument("base")
    m.add_argument("--rev", help="compare with this commit, not the working tree")
    m.add_argument("--each", action="store_true", help="check each Move: commit of BASE..HEAD (or ..REV)")
    for name in ("test-ids", "served", "modules"):
        s = sub.add_parser(name)
        group = s.add_mutually_exclusive_group(required=True)
        group.add_argument("--save", metavar="FILE")
        group.add_argument("--compare", metavar="FILE")
        s.add_argument("--rev", help="check this commit's files (git archive), not the working tree")
        s.add_argument("--python", help="the interpreter of the child (default: the history venv)")
    for hidden in ("_ids", "_served", "_modules"):
        h = sub.add_parser(hidden)
        if hidden == "_ids":
            h.add_argument("suite")
    return p


def main(argv: list[str]) -> int:
    args = parser().parse_args(argv)
    if args.cmd.startswith("_"):  # a child: one JSON line on stdout
        result = {
            "_ids": lambda: collect_ids(args.suite),
            "_served": served_snapshot,
            "_modules": exception_classes,
        }[args.cmd]()
        sys.stdout.flush()
        print(json.dumps(result, sort_keys=True))
        return 0
    commands = {"moves": cmd_moves, "test-ids": cmd_test_ids, "served": cmd_served, "modules": cmd_modules}
    try:
        return commands[args.cmd](args)
    except (CannotRun, OSError, ValueError) as e:
        say(f"cannot run: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
