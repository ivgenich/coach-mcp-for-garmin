"""The tools-file format of config/enabled-tools.txt, for the scripts in this folder.

One tool name per line; text after '#', whitespace and blank lines are ignored: the rule of
ext/tool_policy.py's parse_tool_list(), which reads the file in the server (the scripts do not import the
server). scripts/test-protocol.py, scripts/test-signin.py and scripts/live-check.py read the file
through this module; the shell scripts (deploy.sh, ci-smoke.sh, ci-compose.sh) apply the same rule with
sed. Standard library only.
"""

from __future__ import annotations


def parse(text: str) -> list[str]:
    """The names in the file's text, in the file's order (a name listed twice is there twice)."""
    names = []
    for line in text.splitlines():
        name = "".join(line.split("#", 1)[0].split())
        if name:
            names.append(name)
    return names


def names(path: str) -> set[str] | None:
    """The distinct names in the file at `path`; None if it cannot be read."""
    try:
        with open(path, encoding="utf-8") as f:
            return set(parse(f.read()))
    except OSError:
        return None
