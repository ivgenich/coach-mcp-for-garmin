"""A server sentence named in a case file: `server:NAME` stands for the text constant NAME of
ext/daily_status/consts.py, so a case follows the sentence when its words change.

Read with ast, never imported (the cases load without the server's packages). A name this tree does not have gives
None, and evals/case_expect.py then leaves that alternative out: the case still loads, and is graded by its other
alternatives, in a tree from before the sentence. Its own module because evals/cases.py and case_expect.py must not
read ext/ themselves. Standard library only.
"""

from __future__ import annotations

import ast
import functools
import os

PREFIX = "server:"
CONSTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ext", "daily_status", "consts.py")


@functools.lru_cache(maxsize=4)
def constants(path: str = CONSTS) -> dict:
    """{name: text} of the module's top-level string constants, also those built with + from earlier ones."""
    out: dict = {}
    try:
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read())
    except (OSError, SyntaxError):
        return out

    def text(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Name):
            return out.get(node.id)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = text(node.left), text(node.right)
            return None if left is None or right is None else left + right
        return None

    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            value = text(node.value)
            if value is not None:
                out[node.targets[0].id] = value
    return out


def resolve(items: list, path: str = CONSTS) -> list:
    """`items` with each server:NAME replaced by its text, or left out when this tree has no such constant."""
    known = constants(path)
    named = [known.get(i[len(PREFIX) :]) if isinstance(i, str) and i.startswith(PREFIX) else i for i in items]
    return [i for i in named if i is not None]
