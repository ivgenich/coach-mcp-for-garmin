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

Standard library only; Python 3.10 or newer. Exit status 0 when the check passes, 1 when it fails, 2 when
the table or git cannot be read.
"""

from __future__ import annotations

import argparse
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


def main(argv: list[str] | None = None, root: str = ROOT) -> int:
    parser = argparse.ArgumentParser(prog="ci-structure.py", description=__doc__.split("\n", 1)[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("size", help="no new file over the limit, and no listed file grows")
    how = s.add_mutually_exclusive_group()
    how.add_argument("--update", action="store_true", help="lower the recorded numbers; never raise or add one")
    how.add_argument("--init", action="store_true", help="write the list of large files from the tree (read the diff)")
    args = parser.parse_args(argv)
    return cmd_size(args, root)


if __name__ == "__main__":
    sys.exit(main())
