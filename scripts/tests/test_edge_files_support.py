"""Shared paths and helpers of the edge files' checks (test_edge_files*.py)."""

from __future__ import annotations

import glob
import os
import re
import sys


ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EXT = os.path.join(ROOT, "ext")
sys.path.insert(0, EXT)  # the server modules some tests import (feature_config, telemetry)
CADDYFILE = os.path.join(ROOT, "Caddyfile")
DEPLOY = os.path.join(ROOT, "scripts", "deploy.sh")
ENV_EXAMPLE = os.path.join(ROOT, ".env.example")
README = os.path.join(ROOT, "README.md")
EXT_README = os.path.join(EXT, "README.md")
COMPOSE = os.path.join(ROOT, "compose.yaml")
DOCS_DIR = os.path.join(ROOT, "docs")
SECURITY_MD = os.path.join(ROOT, "SECURITY.md")
CHANGELOG = os.path.join(ROOT, "CHANGELOG.md")
AGENTS_MD = os.path.join(ROOT, "AGENTS.md")


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def code_lines(text):
    """Shell or Caddyfile lines that are not blank and not whole-line comments."""
    return [line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]


def shell_function(text, name):
    """A bash function written as `name() {` ... `}` at the start of a line."""
    match = re.search(r"(?ms)^%s\(\) \{\n.*?^\}\n" % re.escape(name), text)
    if match is None:
        raise AssertionError("no function %s() in the script" % name)
    return match.group(0)


def paragraphs(text):
    """The paragraphs, list items and table rows of a Markdown text."""
    return [p for p in re.split(r"\n\s*\n|\n(?=- |\| )", text) if p.strip()]


def flat(text):
    """Whitespace collapsed, so a pinned text may wrap anywhere."""
    return " ".join(text.split())


def rel(path):
    return os.path.relpath(path, ROOT).replace(os.sep, "/")


def doc(name):
    return os.path.join(DOCS_DIR, name + ".md")


def doc_files():
    """The doc set: README, SECURITY, CHANGELOG, AGENTS.md, docs/*.md, ext/README.md and recipes/**/*.md,
    those that exist. A filled-in `*.local.md` copy (git ignores it) is the user's own file and is never read."""
    paths = [README, SECURITY_MD, CHANGELOG, AGENTS_MD, EXT_README]
    paths += sorted(glob.glob(os.path.join(DOCS_DIR, "*.md")))
    paths += sorted(glob.glob(os.path.join(ROOT, "recipes", "**", "*.md"), recursive=True))
    paths += sorted(glob.glob(os.path.join(ROOT, "deploy", "**", "*.md"), recursive=True))
    return [p for p in paths if os.path.isfile(p) and not p.endswith(".local.md")]


def section(text, heading):
    """The lines under the line `heading` up to the next heading of the same or a higher level."""
    level = len(heading) - len(heading.lstrip("#"))
    match = re.search(r"(?m)^%s[ \t]*$" % re.escape(heading), text)
    if match is None:
        return None
    rest = text[match.end() :]
    end = re.search(r"(?m)^#{1,%d} " % level, rest)
    return rest[: end.start()] if end else rest


def ext_modules():
    """The server's Python files, relative to ext/: the flat modules and the files of its packages
    (ext/<package>/<file>.py is "<package>/<file>.py"); the tests, history_sql and caches left out."""
    found = []
    for folder, dirs, files in os.walk(EXT):
        rel_folder = os.path.relpath(folder, EXT)
        if rel_folder == ".":
            dirs[:] = [d for d in dirs if d not in ("tests", "history_sql")]
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for name in files:
            if name.endswith(".py") and not name.startswith("test_"):
                found.append(name if rel_folder == "." else rel_folder.replace(os.sep, "/") + "/" + name)
    return sorted(found)
