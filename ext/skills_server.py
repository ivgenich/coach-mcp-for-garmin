"""Skills over MCP (SKILLS, on by default from 1.4.2): workflow guides for Claude, served as `skill://` resources.

The MCP Skills extension (`io.modelcontextprotocol/skills`, SEP-2640) lets a server hand a client
Agent Skills: a `SKILL.md` per skill, which the client loads into the model's context only when a skill is
needed. This server serves the guides in `ext/skills/<name>/SKILL.md` (docs/skills.md):

- each skill at `skill://<name>/SKILL.md` (text/markdown), and `skill://index.json` (application/json), the
  same entries as `skills/list` for a client that reads resources only;
- the extension declared under the server's capabilities (`server/discover`, 2026-07-28 era; the legacy
  initialize answer has no field for it), with `skills/list` and `skills/get`, which the extension requires;
- only the skills whose tools this server serves: CATALOGUE names the tools each skill needs, and a skill
  with one of them off (a mode, a switch, GARMIN_ENABLED_TOOLS) is not served at all. A part of a skill
  between `<!-- if: tool_a, tool_b -->` and `<!-- end -->` stays only when those tools are on too, so a
  served text never names a tool the server does not have.

The skills only guide Claude through the read-only tools: none names a tool that changes data, and none tells
Claude to run code. The short always-on safety rules stay in the server instructions (server_instructions.py):
a client loads a skill only on demand.

On by default from 1.4.2 (opt-in in 1.4.0 and 1.4.1). With SKILLS=off launch.main() never imports this module,
and the server's answers are byte for byte what 1.4.1's were without the switch. The pure part (the catalogue, rendering, the entries) is standard library only;
build_extension() imports the mcp SDK (2.x: mcp.server.extension) only when it runs.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Sequence, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
SKILLS_DIR = os.path.join(HERE, "skills")
EXTENSION_ID = "io.modelcontextprotocol/skills"
INDEX_URI = "skill://index.json"
SKILL_MIME = "text/markdown"
INDEX_MIME = "application/json"
# The list and get answers' cache hints (2026-07-28): the catalogue changes only with a redeploy. "private": the
# answers come from a signed-in server, so a shared cache keeps none of them.
TTL_MS = 300_000
CACHE_SCOPE = "private"
# JSON-RPC Invalid params: the extension's answer for an unknown skill URI.
INVALID_PARAMS = -32602


@dataclass(frozen=True)
class SkillSpec:
    """One skill of the catalogue: its name (its folder under ext/skills/) and the tools it needs."""

    name: str
    requires: FrozenSet[str]


# The skills and the tools each one needs. A skill is served only when every tool it needs is on; the tests
# check that a skill names no other tool outside its `<!-- if: ... -->` parts, and none that changes data.
CATALOGUE: Tuple[SkillSpec, ...] = (
    SkillSpec("morning-check-in", frozenset({"get_daily_status"})),
    SkillSpec("weekly-review", frozenset({"get_weekly_status", "compare_periods"})),
    SkillSpec(
        "race-pacing",
        frozenset({"get_courses", "get_course_profile", "get_race_predictions", "get_heart_rate_zones"}),
    ),
    # 1.4.2: the days before a race, with the same tools as race-pacing; its numbers come only from those.
    SkillSpec(
        "race-week",
        frozenset({"get_courses", "get_course_profile", "get_race_predictions", "get_heart_rate_zones"}),
    ),
    SkillSpec(
        "plan-week",
        frozenset({"plan_get", "plan_assess", "plan_preview", "get_daily_status", "get_scheduled_workouts"}),
    ),
    # Served exactly when the server registers analyze_activity (1.4.0, both modes) and get_activities.
    SkillSpec("workout-review", frozenset({"analyze_activity", "get_activities"})),
)

_IF_RE = re.compile(r"<!-- if: ([a-z0-9_]+(?:, [a-z0-9_]+)*) -->")
_END = "<!-- end -->"
_NAME_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


class SkillError(ValueError):
    """A skill file that breaks the format this module serves (a fixed text naming the skill, never its body)."""


@dataclass(frozen=True)
class Skill:
    """A skill as served: its URI, the text after rendering, its frontmatter, and the text's digest and size."""

    name: str
    uri: str
    text: str
    frontmatter: Dict[str, str]

    @property
    def data(self) -> bytes:
        return self.text.encode("utf-8")

    @property
    def digest(self) -> str:
        return "sha256:" + hashlib.sha256(self.data).hexdigest()

    @property
    def size(self) -> int:
        return len(self.data)


def skill_uri(name: str) -> str:
    return f"skill://{name}/SKILL.md"


def skill_path(name: str, root: str = SKILLS_DIR) -> str:
    return os.path.join(root, name, "SKILL.md")


def read_source(name: str, root: str = SKILLS_DIR) -> str:
    """The SKILL.md of `name` as written, before rendering."""
    with open(skill_path(name, root), encoding="utf-8", newline="") as f:
        return f.read()


def conditions(source: str) -> List[Tuple[FrozenSet[str], str]]:
    """The `<!-- if: ... -->` parts of `source`: (the tools each needs, its text). SkillError when the markers
    do not pair up or nest."""
    out: List[Tuple[FrozenSet[str], str]] = []
    current: Optional[Tuple[FrozenSet[str], List[str]]] = None
    for line in source.split("\n"):
        match = _IF_RE.fullmatch(line)
        if match:
            if current is not None:
                raise SkillError("a skill's <!-- if --> parts must not nest")
            current = (frozenset(match.group(1).split(", ")), [])
        elif line == _END:
            if current is None:
                raise SkillError("a skill has <!-- end --> without <!-- if -->")
            out.append((current[0], "\n".join(current[1])))
            current = None
        elif current is not None:
            current[1].append(line)
        elif "<!--" in line:
            raise SkillError("a skill has a comment that is not an <!-- if --> or <!-- end --> line")
    if current is not None:
        raise SkillError("a skill has <!-- if --> without <!-- end -->")
    return out


def render(source: str, allowed: Iterable[str]) -> str:
    """`source` for a server serving `allowed`: each `<!-- if: ... -->` part kept, without its two marker lines,
    when every tool it names is allowed, dropped whole otherwise."""
    conditions(source)  # SkillError for markers that do not pair up
    tools = frozenset(allowed)
    kept: List[str] = []
    keep = True
    for line in source.split("\n"):
        match = _IF_RE.fullmatch(line)
        if match:
            keep = frozenset(match.group(1).split(", ")) <= tools
        elif line == _END:
            keep = True
        elif keep:
            kept.append(line)
    return "\n".join(kept)


def unconditional(source: str) -> str:
    """`source` without its `<!-- if: ... -->` parts: the text every served copy holds."""
    return render(source, ())


def frontmatter(text: str) -> Dict[str, str]:
    """The YAML frontmatter of a SKILL.md: `name` and `description`, one line each, plain scalars (the only form
    these files use, so no YAML parser is needed). SkillError for anything else."""
    if not text.startswith("---\n"):
        raise SkillError("a skill must start with its --- frontmatter")
    end = text.find("\n---\n", 4)
    if end < 0:
        raise SkillError("a skill's frontmatter has no closing ---")
    out: Dict[str, str] = {}
    for line in text[4:end].split("\n"):
        key, sep, value = line.partition(": ")
        if not sep or key not in ("name", "description") or key in out or not value.strip():
            raise SkillError("a skill's frontmatter holds only one-line name and description fields")
        if value != value.strip() or value[0] in "\"'[{>|&*!%@`#" or ": " in value or " #" in value:
            raise SkillError("a skill's frontmatter values must be plain one-line text")
        out[key] = value
    if set(out) != {"name", "description"}:
        raise SkillError("a skill's frontmatter needs name and description")
    if not _NAME_RE.fullmatch(out["name"]) or len(out["name"]) > 64 or len(out["description"]) > 1024:
        raise SkillError("a skill's name or description breaks the Agent Skills limits")
    return out


def served_specs(allowed: Iterable[str], catalogue: Sequence[SkillSpec] = CATALOGUE) -> List[SkillSpec]:
    """The catalogue's skills whose tools are all in `allowed`, in catalogue order."""
    tools = frozenset(allowed)
    return [spec for spec in catalogue if spec.requires <= tools]


def load(allowed: Iterable[str], root: str = SKILLS_DIR, catalogue: Sequence[SkillSpec] = CATALOGUE) -> List[Skill]:
    """The skills a server serving `allowed` serves, rendered. SkillError when a file breaks the format or its
    frontmatter name is not its folder's (the extension requires them equal)."""
    tools = frozenset(allowed)
    out = []
    for spec in served_specs(tools, catalogue):
        text = render(read_source(spec.name, root), tools)
        meta = frontmatter(text)
        if meta["name"] != spec.name:
            raise SkillError(f"skill {spec.name}: its frontmatter name differs from its folder's")
        out.append(Skill(spec.name, skill_uri(spec.name), text, meta))
    return out


def entry(skill: Skill) -> Dict[str, Any]:
    """The `skills/list` and `skills/get` entry of `skill`: its URI, its frontmatter as is, and the manifest of
    its one file (URI, SHA-256 digest and byte size of the bytes served)."""
    return {
        "uri": skill.uri,
        "frontmatter": dict(skill.frontmatter),
        "resources": [{"uri": skill.uri, "digest": skill.digest, "size": skill.size}],
    }


def index_text(skills: Sequence[Skill]) -> str:
    """`skill://index.json`: {"skills": [entry, ...]}, the entries of `skills/list`, as compact sorted JSON."""
    return json.dumps({"skills": [entry(s) for s in skills]}, sort_keys=True, separators=(",", ":"))


def list_result(skills: Sequence[Skill]) -> Dict[str, Any]:
    """The `skills/list` result: every entry on one page, with the cache hints."""
    return {"skills": [entry(s) for s in skills], "ttlMs": TTL_MS, "cacheScope": CACHE_SCOPE}


def get_result(skills: Sequence[Skill], uri: str) -> Optional[Dict[str, Any]]:
    """The `skills/get` result for `uri`, or None when this server serves no skill there."""
    for skill in skills:
        if skill.uri == uri:
            return {"skill": entry(skill), "ttlMs": TTL_MS, "cacheScope": CACHE_SCOPE}
    return None


def build_extension(allowed: Iterable[str], root: str = SKILLS_DIR) -> Any:
    """The mcp SDK extension that serves the skills of `allowed` (MCPServer(extensions=[...])). Imports the SDK."""
    from mcp.server.extension import Extension, MethodBinding, ResourceBinding
    from mcp.server.mcpserver.resources.types import TextResource
    from mcp.shared.exceptions import MCPError
    from mcp_types import RequestParams

    import telemetry

    skills = load(allowed, root)
    index = index_text(skills)

    class ListParams(RequestParams):  # type: ignore[misc]  # the SDK's pydantic model (Any to mypy)
        cursor: Optional[str] = None

    class GetParams(RequestParams):  # type: ignore[misc]
        uri: str

    async def list_skills(ctx: Any, params: Any) -> Dict[str, Any]:
        # One page: the catalogue is small. A cursor this server never gave is an invalid one.
        if getattr(params, "cursor", None):
            raise MCPError(code=INVALID_PARAMS, message="Invalid cursor")
        return list_result(skills)

    async def get_skill(ctx: Any, params: Any) -> Dict[str, Any]:
        result = get_result(skills, params.uri)
        if result is None:
            raise MCPError(code=INVALID_PARAMS, message="Unknown skill")
        # TRACING=on only (else a no-op): which guide was loaded, by its own name in the catalogue. An unknown URI is
        # a client's text and is never counted.
        name = next(s.name for s in skills if s.uri == params.uri)
        telemetry.metric_count("coach.skills.loaded", attrs={"coach.skill.name": name})
        return result

    class SkillsExtension(Extension):  # type: ignore[misc]
        identifier = EXTENSION_ID

        def settings(self) -> Dict[str, Any]:
            return {}  # no directoryRead: each skill is one file

        def resources(self) -> List[Any]:
            out = [
                ResourceBinding(
                    TextResource(
                        uri=s.uri,
                        name=s.name,
                        description=s.frontmatter["description"],
                        mime_type=SKILL_MIME,
                        text=s.text,
                    )
                )
                for s in skills
            ]
            out.append(
                ResourceBinding(
                    TextResource(
                        uri=INDEX_URI,
                        name="skills-index",
                        description="The skills this server serves, as skills/list gives them.",
                        mime_type=INDEX_MIME,
                        text=index,
                    )
                )
            )
            return out

        def methods(self) -> List[Any]:
            return [
                MethodBinding("skills/list", ListParams, list_skills),
                MethodBinding("skills/get", GetParams, get_skill),
            ]

    return SkillsExtension()


def served_names(allowed: Iterable[str]) -> List[str]:
    """The names of the skills a server serving `allowed` serves (the startup log line)."""
    return [spec.name for spec in served_specs(allowed)]


def catalogue_names(catalogue: Sequence[SkillSpec] = CATALOGUE) -> List[str]:
    return [spec.name for spec in catalogue]


def requires_tools(catalogue: Sequence[SkillSpec] = CATALOGUE) -> FrozenSet[str]:
    """Every tool some skill of the catalogue needs."""
    return frozenset().union(*(spec.requires for spec in catalogue))
