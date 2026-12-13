#!/usr/bin/env python3
"""Structure checks of the repository (AGENTS.md, "Small files").

    python -B scripts/ci-structure.py size             check
    python -B scripts/ci-structure.py size --update    lower the recorded numbers to the tree's
    python -B scripts/ci-structure.py size --init      write the list of large files from the tree

size: no Python module, shell script or Markdown page over the limit (800 lines) appears, and none that is
over it grows. The files are the ones git would commit (tracked and new, ignored ones left out), of the
types *.py, *.sh and *.md; a file's lines are what `wc -l` counts, plus a last line with no newline.
scripts/ci-structure.json holds the limit, the paths left out ("exempt": a path, or a folder when it ends
in /, each with its reason) and the files over the limit today ("over": {path: lines}).

- A file over the limit that "over" does not list fails: split it by topic.
- A listed file with more lines than recorded fails: put the new code in a new module.
- A listed file with fewer lines, at the limit or under it, or gone, only gets a note: `--update` lowers its
  number or takes it off. A shrink never fails, so two branches that both cut lines from a listed file do
  not fight over its number; lower the numbers once the branches are merged.

--update only lowers numbers and takes files off; it never adds a file or raises a number. A fix that
cannot wait may raise one number by hand, with the reason in the commit message. --init rewrites "over"
from the tree (new files and higher numbers too): for the first table only; read its diff.

    python -B scripts/ci-structure.py imports            check
    python -B scripts/ci-structure.py imports --update   take stale pairs off "lazy_upward"

imports: imports in ext/ go one way (AGENTS.md: core, then rules and stores, then answers, then tools, then
launch). The table's "layers" lists ext/'s modules, lowest layer first, each layer {"name", "modules"}; a
package ext/<pkg>/ is one module, its top name. Read with ast, nothing is imported; ext/tests is left out.

- Every module of ext/ is in exactly one layer: a new module fails until it is placed.
- An import at module level (also in a class body, under try or if) goes to the same layer or a lower one,
  and module-level imports form no circle. An import under `if TYPE_CHECKING:` is not counted.
- An import inside a function that goes to a higher layer is allowed only when "lazy_upward" lists the pair
  ("a -> b"). That list only shrinks: --update takes off the pairs the code no longer has; a new pair is
  typed by hand, with a comment in the code saying why the import is lazy.
- Outside a package, code imports the package, never one of its modules (`plan_store`, not
  `plan_store.base`): the package's __init__.py re-exports what others use.
- "packages" may give a package's own layers ({"plan_engine": [["core"], ["fill", "load"], ["__init__"]]},
  its modules lowest first): then the same rules hold between the modules inside it. Inside a package,
  `import pkg`, `from pkg import name` and `from . import name` (a name that is no file of it) load its
  __init__.py, so they count as imports of "__init__".
  importlib.import_module("name") and __import__("name") with a constant name count as imports.

Standard library only; Python 3.10 or newer. Exit status 0 when the check passes, 1 when it fails, 2 when
the table or git cannot be read.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TABLE = os.path.join("scripts", "ci-structure.json")
TYPES = (".py", ".sh", ".md")
UPDATE = "python -B scripts/ci-structure.py size --update"


class TableError(Exception):
    """The table cannot be read or has the wrong shape."""


def say(msg: str) -> None:
    print(f"ci-structure: {msg}", flush=True)


def git_files(root: str) -> list[str]:
    """The files git would commit, tracked and new (ignored ones left out), as paths from the root."""
    out = subprocess.run(
        ["git", "-C", root, "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        capture_output=True,
        check=True,
    ).stdout
    return sorted({p for p in out.decode("utf-8", "surrogateescape").split("\0") if p})


def count_lines(path: str) -> int:
    """The lines `wc -l` counts, plus a last line that has no newline."""
    with open(path, "rb") as f:
        data = f.read()
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def is_exempt(rel: str, exempt: dict[str, str]) -> bool:
    return any(rel.startswith(p) if p.endswith("/") else rel == p for p in exempt)


def load_table(root: str) -> dict:
    try:
        with open(os.path.join(root, TABLE), encoding="utf-8") as f:
            table = json.load(f)
    except (OSError, ValueError) as e:
        raise TableError(f"cannot read {TABLE}: {e}") from e
    if not isinstance(table, dict):
        raise TableError(f"{TABLE} must be an object")
    limit, exempt, over = table.get("limit"), table.get("exempt"), table.get("over")
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        raise TableError(f'{TABLE}: "limit" must be a whole number above 0')
    if not isinstance(exempt, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in exempt.items()):
        raise TableError(f'{TABLE}: "exempt" must be an object {{path: reason}}')
    if not isinstance(over, dict) or not all(
        isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) for k, v in over.items()
    ):
        raise TableError(f'{TABLE}: "over" must be an object {{path: lines}}')
    return table


def measure(root: str, files: list[str], exempt: dict[str, str]) -> dict[str, int]:
    """{path: lines} for every file of the counted types that is not exempt."""
    sizes = {}
    for rel in files:
        path = os.path.join(root, rel)
        if rel.endswith(TYPES) and not is_exempt(rel, exempt) and os.path.isfile(path):
            sizes[rel] = count_lines(path)
    return sizes


def size_problems(table: dict, sizes: dict[str, int]) -> tuple[list[str], list[str]]:
    """(problems, notes) of the size rule for the measured SIZES against TABLE."""
    limit, exempt, over = table["limit"], table["exempt"], table["over"]
    problems, notes = [], []
    for rel, lines in sorted(sizes.items()):
        if lines > limit and rel not in over:
            problems.append(
                f"{rel}: {lines} lines, over the limit ({limit}): a new file over the limit; split it by topic"
            )
    for rel, was in sorted(over.items()):
        now = sizes.get(rel)
        if is_exempt(rel, exempt):
            problems.append(f'{rel}: listed in "over" but exempt; take it off "over"')
        elif now is None:
            notes.append(f"{rel}: gone; take it off the table ({UPDATE})")
        elif now > was:
            problems.append(
                f"{rel}: {now} lines, recorded {was}: grew by {now - was}; put the new code in a new module"
            )
        elif now <= limit:
            notes.append(f"{rel}: {now} lines, at or under the limit ({limit}): take it off the table ({UPDATE})")
        elif now < was:
            notes.append(f"{rel}: {now} lines, recorded {was}: the number can be lowered ({UPDATE})")
    return problems, notes


def lowered(table: dict, sizes: dict[str, int]) -> dict[str, int]:
    """TABLE's "over" with each number lowered to the tree's, and files gone or at the limit taken off.
    A number never goes up and no file is added."""
    limit = table["limit"]
    return {
        rel: min(was, sizes[rel])
        for rel, was in sorted(table["over"].items())
        if sizes.get(rel, 0) > limit and not is_exempt(rel, table["exempt"])
    }


def write_table(root: str, table: dict) -> None:
    with open(os.path.join(root, TABLE), "w", encoding="utf-8") as f:
        json.dump(table, f, indent=1)
        f.write("\n")


def cmd_size(args: argparse.Namespace, root: str) -> int:
    try:
        table = load_table(root)
        files = git_files(root)
    except TableError as e:
        say(f"size: {e}")
        return 2
    except (OSError, subprocess.CalledProcessError) as e:
        say(f"size: git ls-files failed: {e}")
        return 2
    sizes = measure(root, files, table["exempt"])
    if args.init or args.update:
        if args.init:
            over = {rel: n for rel, n in sorted(sizes.items()) if n > table["limit"]}
        else:
            over = lowered(table, sizes)
        changed = sorted(rel for rel in set(over) | set(table["over"]) if over.get(rel) != table["over"].get(rel))
        table["over"] = over
        write_table(root, table)
        say(f"size: wrote {len(over)} files to {TABLE}, {len(changed)} changed; read the diff")
    problems, notes = size_problems(table, sizes)
    for note in notes:
        say(f"size: note: {note}")
    for p in problems:
        say(f"size: {p}")
    say(
        f"size: {len(sizes)} files checked, {len(table['over'])} listed over {table['limit']} lines: "
        f"{'FAIL' if problems else 'PASS'}"
    )
    return 1 if problems else 0


# ---------------------------------------------------------------- imports

Edge = tuple[str, str, str, str, int]  # (from module, to module, "top" | "lazy", file, line)


def ext_files(files: list[str]) -> dict[str, str]:
    """{path: module} for the Python files of ext/ (tests left out): ext/x.py is x, ext/pkg/... is pkg."""
    found = {}
    for rel in files:
        parts = rel.split("/")
        if parts[0] == "ext" and rel.endswith(".py") and len(parts) >= 2 and parts[1] != "tests":
            found[rel] = parts[1][:-3] if len(parts) == 2 else parts[1]
    return found


def _sub(rel: str) -> str:
    """A package file's own name inside the package: ext/pkg/core.py is core, ext/pkg/__init__.py __init__."""
    parts = rel.split("/")
    return parts[2][:-3] if len(parts) == 3 else parts[2]


def _is_type_checking(node: ast.If) -> bool:
    test = node.test
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _whole(top: str, own: str) -> tuple[str, str | None]:
    """The target of importing the module TOP as a whole: inside OWN's own package that loads its
    __init__.py, the package's top layer."""
    return (top, "__init__" if top == own else None)


def _targets(node: ast.AST, own: str, subs: set[str]) -> list[tuple[str, str | None]]:
    """(module, module inside it or None) for each import NODE makes: absolute names, relative ones (inside
    OWN's package) and import_module("name") / __import__("name") with a constant. Inside a package,
    `import pkg`, `from pkg import name` and `from . import name` with a name that is no file of the package
    go through the package's facade: their target is pkg.__init__."""
    if isinstance(node, ast.Import):
        found = []
        for a in node.names:
            parts = a.name.split(".")
            found.append((parts[0], parts[1]) if len(parts) > 1 else _whole(parts[0], own))
        return found
    if isinstance(node, ast.ImportFrom):
        if node.level:
            if node.module:
                return [(own, node.module.split(".")[0])]
            return [(own, a.name if a.name in subs else "__init__") for a in node.names]
        if not node.module:
            return []
        top, _, rest = node.module.partition(".")
        if rest:
            return [(top, rest.split(".")[0])]
        return [(top, a.name) if top == own and a.name in subs else _whole(top, own) for a in node.names]
    if (
        isinstance(node, ast.Call)
        and node.args
        and getattr(node.func, "attr", getattr(node.func, "id", "")) in ("import_module", "__import__")
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    ):
        name = node.args[0].value.split(".")
        return [(name[0], name[1]) if len(name) > 1 else _whole(name[0], own)]
    return []


def file_imports(text: str, own: str, subs: set[str]) -> list[tuple[str, str | None, str, int]]:
    """(module, module inside it, "top" | "lazy", line) for each import of one file; TYPE_CHECKING ones left
    out."""
    found: list[tuple[str, str | None, str, int]] = []

    def visit(node: ast.AST, where: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.If) and _is_type_checking(child):
                for sub in child.orelse:
                    visit(sub, where)
                continue
            here = "lazy" if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)) else where
            for target, inner in _targets(child, own, subs):
                found.append((target, inner, here, getattr(child, "lineno", 0)))
            visit(child, here)

    visit(ast.parse(text), "top")
    return found


def collect_edges(root: str, files: list[str]) -> tuple[list[Edge], list[Edge], list[str]]:
    """(edges between modules, edges inside packages as "pkg.sub", facade problems) of ext/."""
    paths = ext_files(files)
    modules = set(paths.values())
    subs: dict[str, set[str]] = {}
    for rel, module in paths.items():
        if rel.count("/") >= 2:
            subs.setdefault(module, set()).add(_sub(rel))
    edges, inner_edges, facade = [], [], []
    for rel, own in sorted(paths.items()):
        with open(os.path.join(root, rel), encoding="utf-8") as f:
            text = f.read()
        for target, inner, where, line in file_imports(text, own, subs.get(own, set())):
            if target not in modules:
                continue
            if target != own:
                edges.append((own, target, where, rel, line))
                if inner and target in subs and inner in subs[target]:
                    facade.append(
                        f"{rel}:{line} imports {target}.{inner}: import the package {target} (its __init__.py "
                        "re-exports what others use)"
                    )
            elif inner and rel.count("/") >= 2 and inner != _sub(rel):
                inner_edges.append((f"{own}.{_sub(rel)}", f"{own}.{inner}", where, rel, line))
    return edges, inner_edges, facade


def _cycles(graph: dict[str, set[str]]) -> list[list[str]]:
    """The strongly connected parts of more than one node (Tarjan's algorithm, without recursion)."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on: set[str] = set()
    out = []
    for start in sorted(graph):
        if start in index:
            continue
        work = [(start, iter(sorted(graph.get(start, ()))))]
        index[start] = low[start] = len(index)
        stack.append(start)
        on.add(start)
        while work:
            v, it = work[-1]
            w = next(it, None)
            if w is not None:
                if w not in index:
                    index[w] = low[w] = len(index)
                    stack.append(w)
                    on.add(w)
                    work.append((w, iter(sorted(graph.get(w, ())))))
                elif w in on:
                    low[v] = min(low[v], index[w])
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[v])
            if low[v] == index[v]:
                part = []
                while True:
                    w = stack.pop()
                    on.discard(w)
                    part.append(w)
                    if w == v:
                        break
                if len(part) > 1:
                    out.append(sorted(part))
    return out


def layer_of(layers: list) -> tuple[dict[str, int], list[str], list[str]]:
    """({module: layer index}, layer names, problems with the table's layers)."""
    where: dict[str, int] = {}
    names, problems = [], []
    for i, layer in enumerate(layers):
        if not isinstance(layer, dict) or not isinstance(layer.get("modules"), list):
            raise TableError(f'{TABLE}: each of "layers" must be {{"name": ..., "modules": [...]}}')
        names.append(str(layer.get("name", i)))
        for m in layer["modules"]:
            if m in where:
                problems.append(f"{m}: in two layers ({names[where[m]]} and {names[i]})")
            where[m] = i
    return where, names, problems


def direction_problems(
    edges: list[Edge], where: dict[str, int], names: list[str], lazy_ok: set[str], label: str
) -> tuple[list[str], set[str]]:
    """(problems, the "a -> b" lazy upward pairs in use) for EDGES against the layers WHERE."""
    problems, used = [], set()
    for a, b, kind, rel, line in edges:
        if a not in where or b not in where or where[b] <= where[a]:
            continue
        pair = f"{a} -> {b}"
        if kind == "lazy":
            used.add(pair)
            if pair in lazy_ok:
                continue
            problems.append(
                f"{rel}:{line}: {a} imports {b} (layer {names[where[b]]}) inside a function from layer "
                f'{names[where[a]]}: an upward import; move the code down, or list "{pair}" in {label} with a '
                "comment in the code saying why"
            )
        else:
            problems.append(
                f"{rel}:{line}: {a} imports {b} (layer {names[where[b]]}) from layer {names[where[a]]}: imports go "
                "to the same layer or a lower one"
            )
    top: dict[str, set[str]] = {}
    for a, b, kind, _rel, _line in edges:
        if kind == "top":
            top.setdefault(a, set()).add(b)
    for part in _cycles(top):
        problems.append(f"a circle of module-level imports: {' -> '.join(part)}")
    return problems, used


def imports_problems(table: dict, root: str, files: list[str]) -> tuple[list[str], list[str], set[str]]:
    """(problems, notes, the lazy upward pairs in use) of the imports rule."""
    layers, lazy = table.get("layers"), table.get("lazy_upward", [])
    packages = table.get("packages", {})
    if not isinstance(layers, list) or not isinstance(lazy, list) or not isinstance(packages, dict):
        raise TableError(f'{TABLE}: "layers" and "lazy_upward" must be lists, "packages" an object')
    where, names, problems = layer_of(layers)
    edges, inner_edges, facade = collect_edges(root, files)
    modules = set(ext_files(files).values())
    problems += [f"{m}: a module of ext/ in no layer of {TABLE}: place it" for m in sorted(modules - set(where))]
    notes = [f"{m}: in a layer but not in ext/: take it off" for m in sorted(set(where) - modules)]
    found, used = direction_problems(edges, where, names, set(lazy), '"lazy_upward"')
    problems += found + facade
    for package, order in sorted(packages.items()):
        inner_where = {f"{package}.{m}": i for i, layer in enumerate(order) for m in layer}
        mine = [e for e in inner_edges if e[0].split(".")[0] == package]
        found, inner_used = direction_problems(
            mine, inner_where, [str(i) for i in range(len(order))], set(lazy), '"lazy_upward"'
        )
        problems += found
        used |= inner_used
        subs = {f"{package}.{_sub(rel)}" for rel, m in ext_files(files).items() if m == package and rel.count("/") >= 2}
        problems += [f'{s}: in no layer of "packages"["{package}"]: place it' for s in sorted(subs - set(inner_where))]
    notes += [
        f'"{pair}": no such upward import any more; take it off ("imports --update")'
        for pair in lazy
        if pair not in used
    ]
    return problems, notes, used


def cmd_imports(args: argparse.Namespace, root: str) -> int:
    try:
        table = load_table(root)
        files = git_files(root)
        problems, notes, used = imports_problems(table, root, files)
    except TableError as e:
        say(f"imports: {e}")
        return 2
    except (OSError, subprocess.CalledProcessError) as e:
        say(f"imports: cannot read the tree: {e}")
        return 2
    except SyntaxError as e:
        say(f"imports: {e.filename}:{e.lineno}: does not parse")
        return 2
    if args.update:
        kept = [pair for pair in table.get("lazy_upward", []) if pair in used]
        say(f'imports: took {len(table.get("lazy_upward", [])) - len(kept)} pair(s) off "lazy_upward"')
        table["lazy_upward"] = kept
        write_table(root, table)
        notes = [n for n in notes if "imports --update" not in n]
    for note in notes:
        say(f"imports: note: {note}")
    for p in problems:
        say(f"imports: {p}")
    count = len(ext_files(files).values())
    say(
        f"imports: {count} files of ext/ checked against {len(table['layers'])} layers: {'FAIL' if problems else 'PASS'}"
    )
    return 1 if problems else 0


def main(argv: list[str] | None = None, root: str = ROOT) -> int:
    parser = argparse.ArgumentParser(prog="ci-structure.py", description=__doc__.split("\n", 1)[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("size", help="no new file over the limit, and no listed file grows")
    how = s.add_mutually_exclusive_group()
    how.add_argument("--update", action="store_true", help="lower the recorded numbers; never raise or add one")
    how.add_argument("--init", action="store_true", help="write the list of large files from the tree (read the diff)")
    i = sub.add_parser("imports", help="imports in ext/ go one way, from a higher layer to the same or a lower one")
    i.add_argument("--update", action="store_true", help='take stale pairs off "lazy_upward"; never add one')
    args = parser.parse_args(argv)
    return cmd_size(args, root) if args.cmd == "size" else cmd_imports(args, root)


if __name__ == "__main__":
    sys.exit(main())
