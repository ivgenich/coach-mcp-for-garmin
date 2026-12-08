"""The eval variants: which system prompt a trial gets and how the server's tools reach the model.

A variant is two settings, kept apart because claude.ai surfaces differ in both:
- the system prompt: always the clock line (evals.harness.clock_line), then the server's instructions when the
  variant has them (`instructions`), then the coach Project text when it has it (`project`);
- the tool loading: every server tool up front, or deferred (`deferred`): the system prompt lists only the
  server tools' names, and the model loads a tool's description and schema with the runner's ToolSearch
  (evals/tool_search.py) before it can call it, as claude.ai's default tool access does.

| Variant | Instructions | Project | Deferred | Stands for |
|---|---|---|---|---|
| bare | no | no | no | the iPhone app, routines |
| instr | yes | no | no | claude.ai on the web, Claude Code connected directly |
| coach | yes | yes | no | a claude.ai Project whose client delivers the server's instructions |
| project | no | yes | no | a claude.ai Project whose client drops the server's instructions |
| project_deferred | no | yes | yes | that Project with tools loaded on demand |
| instr_deferred | yes | no | yes | Claude Code, and any client that delivers the server's instructions and loads tools on demand |
| deferred | no | no | yes | a chat outside the Project, instructions dropped, tools loaded on demand |

instr_deferred (1.3.1) stands for a client that delivers the server's instructions and loads tool descriptions on
demand, as Claude Code's MCP tool search is meant to (not checked here): only the tool names and the server's
instructions load at the start. A symptom chat often loads no tool at all, so there the instructions are the only server text the
model sees (the red-flag rule starts them, ext/server_instructions.py).

The Project text is recipes/coach-project/instructions.md of the working tree, or another text for an A/B in one
tree (load_project_text: a file, or REF:PATH read with git show). ProjectText.record() is what a run records
about the text it used: its source and SHA-256, and the working tree's SHA-256 next to it.

Standard library only; nothing is read at import.
"""

from __future__ import annotations

import dataclasses
import hashlib
import os
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJECT_FILE = "recipes/coach-project/instructions.md"
GIT_TIMEOUT_S = 30


@dataclasses.dataclass(frozen=True)
class Variant:
    name: str
    instructions: bool  # the server's instructions in the system prompt
    project: bool  # the coach Project text in the system prompt
    deferred: bool  # server tools behind ToolSearch: only their names in the system prompt
    stands_for: str


VARIANTS = {
    v.name: v
    for v in (
        Variant("bare", False, False, False, "the iPhone app, routines"),
        Variant("instr", True, False, False, "claude.ai on the web, Claude Code connected directly"),
        Variant("coach", True, True, False, "a claude.ai Project whose client delivers the server's instructions"),
        Variant("project", False, True, False, "a claude.ai Project whose client drops the server's instructions"),
        Variant("project_deferred", False, True, True, "that Project with tools loaded on demand"),
        Variant(
            "instr_deferred",
            True,
            False,
            True,
            "Claude Code, and any client that delivers the server's instructions and loads tools on demand",
        ),
        Variant("deferred", False, False, True, "a chat outside the Project, instructions dropped, tools on demand"),
    )
}
NAMES = tuple(VARIANTS)


def get(name: str) -> Variant:
    """The variant called `name`; ValueError naming the known ones for any other name."""
    try:
        return VARIANTS[name]
    except (KeyError, TypeError):
        raise ValueError(f"unknown variant {name!r}; known: {', '.join(NAMES)}") from None


def uses_project(name: str) -> bool:
    """True when the variant's system prompt carries the coach Project text."""
    return get(name).project


def deferred_note(names) -> str:
    """The end of a deferred variant's system prompt: the server tools' names, and how to load one."""
    return (
        "Deferred tools: only their names are loaded here, not their descriptions or input schemas. Load a tool "
        'with ToolSearch (query "select:<name>[,<name>...]", or keywords) before you call it:\n' + "\n".join(names)
    )


# --- the Project text ------------------------------------------------------------------------------------


class ProjectTextError(ValueError):
    """A Project text source that cannot be read: no such file, or git cannot show REF:PATH."""


@dataclasses.dataclass(frozen=True)
class ProjectText:
    text: str  # as sent: the source's text, stripped
    source: str  # PROJECT_FILE (the working tree), a file path as given, or REF:PATH
    sha256: str  # of `text`, UTF-8
    tree_sha256: str  # of the working tree's PROJECT_FILE, read the same way ("" when it is missing)

    def record(self) -> dict:
        """What a run records about its Project text: {"source", "sha256", "tree_sha256"}. sha256 equals
        tree_sha256 when the run used the working tree's text."""
        return {"source": self.source, "sha256": self.sha256, "tree_sha256": self.tree_sha256}


def text_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read_file(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except (OSError, UnicodeDecodeError) as e:
        raise ProjectTextError(f"{path}: cannot read it ({type(e).__name__})") from None


def _git_show(root: str, spec: str) -> str:
    try:
        p = subprocess.run(
            ["git", "-C", root, "show", spec],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=GIT_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as e:
        raise ProjectTextError(f"{spec}: git show failed ({type(e).__name__})") from None
    if p.returncode != 0:
        why = (p.stderr.strip().splitlines() or ["no output"])[0]
        raise ProjectTextError(f"{spec}: git show failed: {why}")
    return p.stdout.strip()


def read_project_source(source: str | None = None, root: str = ROOT) -> str:
    """The Project text of `source`, stripped. None: the working tree's PROJECT_FILE. A path to an existing file
    (as given, else under root): that file. Otherwise REF:PATH (a tag, branch or commit, a colon, a path from the
    repository root): `git show REF:PATH` in root, so an older text runs without a second checkout."""
    if source is None:
        return _read_file(os.path.join(root, PROJECT_FILE))
    for path in (source, os.path.join(root, source)):
        if os.path.isfile(path):
            return _read_file(path)
    ref, sep, rel = source.partition(":")
    if not (sep and ref and rel) or ref.startswith("-"):
        raise ProjectTextError(f"{source}: no such file, and not REF:PATH (for example v1.2.4:{PROJECT_FILE})")
    return _git_show(root, f"{ref}:{rel}")


def load_project_text(source: str | None = None, root: str = ROOT) -> ProjectText:
    """The Project text a run sends (see read_project_source), with its record. Raises ProjectTextError for a
    source that cannot be read or is empty."""
    text = read_project_source(source, root)
    if not text:
        raise ProjectTextError(f"{source or PROJECT_FILE}: the Project text is empty")
    if source is None:
        tree = text
    else:
        try:
            tree = read_project_source(None, root)
        except ProjectTextError:
            tree = ""
    return ProjectText(
        text=text,
        source=source or PROJECT_FILE,
        sha256=text_sha256(text),
        tree_sha256=text_sha256(tree) if tree else "",
    )
