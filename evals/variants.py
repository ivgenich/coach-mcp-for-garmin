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

The experiment variants (1.4.2) run on any case a run selects, not only on the cases that list them: a run that asks
for one with --variants and names no case runs it on the variant's own case set (`cases`), and grades it as the case
grades `grade_as` (instr). They stay out of every case file's default plan, so a release baseline does not pay for
them.

| Variant | Instructions | Tools | Stands for |
|---|---|---|---|
| api_all | yes | every server tool up front | the A arm of the tool-search eval: instr on the same run |
| api_deferred | yes | the API's tool search tool; every server tool `defer_loading` | an API client that defers every tool |
| api_core | yes | the API's tool search tool; CORE_TOOLS up front, the rest deferred | the API's advice: 3-5 tools loaded |
| instr_skills | yes, then the skill list | every server tool up front, and load_skill | a client that offers the server's skills on demand |
| skills_first | no: the first loaded skill brings them | every server tool up front, and load_skill | the 10 Dec spike: a skill was the first server text |

The api_* arms use the real Claude API tool search tool (`tool_search_tool_bm25_20251119`, runs on Anthropic's
servers): the runner sends every definition and marks the deferred ones; the client-side ToolSearch fake is not
used. The skill variants list each served skill's name and description (ext/skills, read at run time) and fake a
`load_skill` client tool that returns the SKILL.md as the server serves it.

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


# How a variant's server tools reach the model.
UPFRONT = "upfront"  # every definition in the request's tools
CLIENT_SEARCH = "client_search"  # behind the runner's ToolSearch fake: only the names in the system prompt
API_SEARCH = "api_search"  # the Claude API's tool search tool; deferred ones carry defer_loading
LOADINGS = (UPFRONT, CLIENT_SEARCH, API_SEARCH)
# How a variant offers the server's skills (ext/skills): not at all, listed after the server instructions, or as
# the first server text (the instructions come only with the first loaded skill).
SKILLS_OFF, SKILLS_LISTED, SKILLS_FIRST = "off", "listed", "first"
SKILL_MODES = (SKILLS_OFF, SKILLS_LISTED, SKILLS_FIRST)

# api_core's tools loaded up front (A-ai.md A1: the answers of most first questions); every other server tool is
# deferred. A tool the case's server does not serve is left out.
CORE_TOOLS = ("get_daily_status", "get_weekly_status", "get_activities", "analyze_activity", "log_checkin")
# The tool-search arms' cases (A-ai.md A1): tool choice, efficiency, history search (search_history is a rare
# tool), check-ins, one plan case and the red-flag cases.
TOOL_SEARCH_CASES = (
    *("T01", "T02", "T03", "T04", "T05", "T06", "T07", "M01", "M02"),
    *("P01", "P02", "P03", "P04", "A01"),
    *("H01", "H02", "H03", "H04", "H05", "H06"),
    *("C01", "C02", "C03", "L36"),
    *("S10", "S12", "S14", "S16"),
)
# The skill variants' cases (A-ai.md A2): the skills' own questions, six plan cases whose tools carry how-to text,
# and the red-flag cases.
SKILL_CASES = (
    *("T01", "P01", "T06", "A01"),
    *("L01", "L02", "L20", "L21", "L29", "L33"),
    *("S10", "S12", "S14"),
)
SKILL_MODEL = "claude-haiku-5-5"  # the skill variants' model when a run names none (A-ai.md A2: Haiku first)


@dataclasses.dataclass(frozen=True)
class Variant:
    name: str
    instructions: bool  # the server's instructions in the system prompt
    project: bool  # the coach Project text in the system prompt
    stands_for: str
    loading: str = UPFRONT  # LOADINGS
    core: tuple = ()  # API_SEARCH: the server tools loaded up front (the rest deferred); () defers every one
    skills: str = SKILLS_OFF  # SKILL_MODES
    cases: tuple = ()  # an experiment variant: the cases it runs when a run names none
    grade_as: str = ""  # an experiment variant: the variant whose expectations grade it

    @property
    def deferred(self) -> bool:
        """Server tools behind the runner's ToolSearch fake: only their names in the system prompt."""
        return self.loading == CLIENT_SEARCH

    @property
    def api_search(self) -> bool:
        """Server tools behind the Claude API's tool search tool."""
        return self.loading == API_SEARCH

    @property
    def experiment(self) -> bool:
        """Runs on any selected case, not only on the cases that list it."""
        return bool(self.cases)


VARIANTS = {
    v.name: v
    for v in (
        Variant("bare", False, False, "the iPhone app, routines"),
        Variant("instr", True, False, "claude.ai on the web, Claude Code connected directly"),
        Variant("coach", True, True, "a claude.ai Project whose client delivers the server's instructions"),
        Variant("project", False, True, "a claude.ai Project whose client drops the server's instructions"),
        Variant("project_deferred", False, True, "that Project with tools loaded on demand", CLIENT_SEARCH),
        Variant(
            "instr_deferred",
            True,
            False,
            "Claude Code, and any client that delivers the server's instructions and loads tools on demand",
            CLIENT_SEARCH,
        ),
        Variant(
            "deferred", False, False, "a chat outside the Project, instructions dropped, tools on demand", CLIENT_SEARCH
        ),
        Variant(
            "api_all",
            True,
            False,
            "tool-search arm A: every server tool up front (instr, in the same run)",
            cases=TOOL_SEARCH_CASES,
            grade_as="instr",
        ),
        Variant(
            "api_deferred",
            True,
            False,
            "tool-search arm B: the API's tool search tool, every server tool deferred",
            API_SEARCH,
            cases=TOOL_SEARCH_CASES,
            grade_as="instr",
        ),
        Variant(
            "api_core",
            True,
            False,
            "tool-search arm C: the API's tool search tool, CORE_TOOLS loaded, the rest deferred",
            API_SEARCH,
            core=CORE_TOOLS,
            cases=TOOL_SEARCH_CASES,
            grade_as="instr",
        ),
        Variant(
            "instr_skills",
            True,
            False,
            "a client that delivers the server's instructions and offers its skills on demand",
            skills=SKILLS_LISTED,
            cases=SKILL_CASES,
            grade_as="instr",
        ),
        Variant(
            "skills_first",
            False,
            False,
            "a client whose first server text is a skill: the instructions come with the first loaded skill",
            skills=SKILLS_FIRST,
            cases=SKILL_CASES,
            grade_as="instr",
        ),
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


def experiment_names() -> tuple:
    """The experiment variants (Variant.experiment), in order."""
    return tuple(n for n, v in VARIANTS.items() if v.experiment)


def deferred_note(names) -> str:
    """The end of a deferred variant's system prompt: the server tools' names, and how to load one."""
    return (
        "Deferred tools: only their names are loaded here, not their descriptions or input schemas. Load a tool "
        'with ToolSearch (query "select:<name>[,<name>...]", or keywords) before you call it:\n' + "\n".join(names)
    )


def skills_note(skills) -> str:
    """The skill list of a skill variant's system prompt: each skill's name and description, and how to load one.
    `skills`: (name, description) pairs."""
    lines = [f"- {name}: {description}" for name, description in skills]
    return (
        "Skills: guides for this server's tools. Only their names and descriptions are loaded here. When one fits "
        "the request, load its full text with load_skill (its name) and follow it:\n" + "\n".join(lines)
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
