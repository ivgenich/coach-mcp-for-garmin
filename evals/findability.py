"""Findability lint: can a tool search find each case's tool from the case's own words? Offline, $0.

    python -m evals.findability [--cases-dir DIR]     the rank of every case's tool today, and the misses
    scripts/evals.sh findability

For each case that names its tool (first_tool, else each tool of tools_all, else the best of tools_any), the
user's prompt is the query and the tools the case's server serves are the catalogue: their names and descriptions
as the real server lists them now (evals.harness, the working tree's ext/), ranked by the same BM25 search as the
runner's ToolSearch (evals.tool_search.rank). A tool that falls below the top TOP places (5: the API tool search's
default results) is a miss. The lint fails on a miss, unless evals/findability.toml lists the case with a rank it
may keep (a known miss): it then fails only when the rank gets worse. A known miss that now ranks in the top TOP
is reported, so its line can go.

The skills (ext/skills, as the server serves them) are ranked the same way: the skill each prompt finds first.
evals/findability.toml [skills] pins that first skill for some cases (1.4.2: a skill whose name or description
over-matches takes the prompts of another, as race-week once took the week's and the day's); the lint fails when
a pinned case finds another skill first.

A prompt is not what a model types into a search; the lint is a floor: a description that loses the words a
user says (a text cut, a rename) shows here before a live run. The API's own BM25 also reads argument names and
descriptions, so its ranks can be better than these, not worse on the words used here.

Needs the evals venv (the server in process). Test: evals/tests/test_findability.py.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import io
import os
import sys
import tomllib

from evals import tool_search

TOP = 5
RULES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "findability.toml")


@dataclasses.dataclass(frozen=True)
class Rank:
    case_id: str
    prompt: str
    tool: str  # the tool ranked (for tools_any: the best ranked of them)
    rank: int | None  # 1 is first; None when the search does not find it at all
    top: tuple  # the first TOP tools the search finds
    skill: str | None  # the skill the prompt finds first (checked for the cases [skills] pins)

    @property
    def miss(self) -> bool:
        return self.rank is None or self.rank > TOP


# The runner's client-side fakes are not server tools: no description of the server's carries them.
CLIENT_TOOLS = frozenset({"ArtifactData", "ToolSearch", "load_skill"})
NOT_FOUND = "not found"  # a known miss whose tool the search does not find at all (no word in common)


def targets(case) -> list[tuple]:
    """[(tools, any_of)]: the server tool(s) a case names, each to rank; any_of True when the best of them counts."""
    exp = case.expect

    def server(names):
        return tuple(t for t in names if t not in CLIENT_TOOLS)

    if exp.first_tool and exp.first_tool not in CLIENT_TOOLS:
        return [((exp.first_tool,), False)]
    if server(exp.tools_all or ()):
        return [((t,), False) for t in server(exp.tools_all)]
    if server(exp.tools_any or ()):
        return [(server(exp.tools_any), True)]
    return []


def prompt_of(case) -> str:
    return case.prompt if isinstance(case.prompt, str) else " ".join(case.prompt)


def place(ranked: list, tool: str) -> int | None:
    return ranked.index(tool) + 1 if tool in ranked else None


def rank_case(case, tools: list[dict], skills=()) -> list[Rank]:
    """The Rank of each target of `case` against `tools` ({"name", "description"}) and `skills` ((name,
    description) pairs)."""
    query = prompt_of(case)
    ranked = tool_search.rank(query, tools)
    skill_ranked = tool_search.rank(query, [{"name": n, "description": d} for n, d in skills])
    out = []
    for names, any_of in targets(case):
        places = {t: place(ranked, t) for t in names}
        if any_of:
            tool = min(names, key=lambda t: (places[t] is None, places[t] or 0))
        else:
            tool = names[0]
        out.append(
            Rank(case.id, query, tool, places[tool], tuple(ranked[:TOP]), skill_ranked[0] if skill_ranked else None)
        )
    return out


def _server_key(case) -> tuple:
    return (case.mode, case.history, case.plan, case.writes, case.checkin, case.analysis)


def served(case, harness=None) -> tuple[list, list]:
    """(tools, skills) the case's server serves: its tool list as MCP lists it, and its skills' (name,
    description), read now from the working tree."""
    from evals import runner

    harness = harness or runner._harness()
    kw = {
        k: v for k, v in zip(("history", "plan", "writes", "checkin", "analysis"), _server_key(case)[1:]) if v != "off"
    }
    with contextlib.redirect_stderr(io.StringIO()):
        g = case.garmin or {}
        state = harness.load_state(g.get("base", "empty"), list(g.get("overlays") or []), {})
        with harness.start_server(mode=case.mode, state=state, now=case.now, tz=case.tz, **kw) as srv:
            tools = [{"name": t["name"], "description": t.get("description") or ""} for t in srv.tools]
    try:
        skills = [(n, d) for n, d, _ in runner.served_skills([t["name"] for t in tools])]
    except Exception:  # noqa: BLE001 - a tree without the skills: rank the tools only
        skills = []
    return tools, skills


def rank_all(cases, serve=served) -> list[Rank]:
    """The Rank of every target of every case that names a tool; one server start per server setting."""
    cache: dict = {}
    out: list[Rank] = []
    for case in cases:
        if not targets(case):
            continue
        key = _server_key(case)
        if key not in cache:
            cache[key] = serve(case)
        tools, skills = cache[key]
        out += rank_case(case, tools, skills)
    return out


def load_rules(path=RULES) -> dict:
    """{case id: the rank its known miss may keep, None for "not found"} from evals/findability.toml ([known])."""
    with open(path, "rb") as f:
        doc = tomllib.load(f)
    known = doc.get("known", {})

    def ok(v):
        return v == NOT_FOUND or (isinstance(v, int) and not isinstance(v, bool) and v > TOP)

    if not isinstance(known, dict) or not all(ok(v) for v in known.values()):
        raise ValueError(f"{path}: [known] maps a case id to the rank (over {TOP}) it may keep, or {NOT_FOUND!r}")
    return {k: None if v == NOT_FOUND else v for k, v in known.items()}


def load_skill_rules(path=RULES) -> dict:
    """{case id: the skill its prompt must find first} from evals/findability.toml ([skills])."""
    with open(path, "rb") as f:
        doc = tomllib.load(f)
    pinned = doc.get("skills", {})
    if not isinstance(pinned, dict) or not all(isinstance(v, str) and v for v in pinned.values()):
        raise ValueError(f"{path}: [skills] maps a case id to the skill its prompt finds first")
    return dict(pinned)


def failures(ranks: list[Rank], known: dict, skills: dict | None = None) -> tuple[list, list]:
    """(failures, notes): a miss not listed, a known miss ranked worse than listed (or not found), a pinned case
    whose prompt finds another skill first (`skills`, [skills]), and, as notes, known misses that now rank in the
    top TOP."""
    fail, notes = [], []
    seen: set = set()
    for r in ranks:
        want = (skills or {}).get(r.case_id)
        if want is not None and r.case_id not in seen:
            seen.add(r.case_id)
            if r.skill != want:
                fail.append(f"{r.case_id}: finds the skill {r.skill or 'none'} first, not {want} ({r.prompt!r})")
    worst: dict = {}
    for r in ranks:
        worst[r.case_id] = max(worst.get(r.case_id, 0), r.rank or 10_000)
        if not r.miss:
            continue
        if r.case_id not in known:
            fail.append(
                f"{r.case_id}: {r.tool} ranks {r.rank or NOT_FOUND} for {r.prompt!r} (top {TOP}: {', '.join(r.top)})"
            )
            continue
        allowed = known[r.case_id]
        if allowed is not None and (r.rank is None or r.rank > allowed):
            fail.append(f"{r.case_id}: {r.tool} ranks {r.rank or NOT_FOUND}, worse than its known {allowed}")
    for case_id in sorted(known):
        if case_id in worst and worst[case_id] <= TOP:
            notes.append(f"{case_id}: now in the top {TOP}; remove it from evals/findability.toml [known]")
    return fail, notes


def table(ranks: list[Rank]) -> str:
    lines = ["| Case | Tool | Rank | Top 5 found | Skill found first |", "|---|---|---|---|---|"]
    for r in ranks:
        lines.append(
            f"| {r.case_id} | {r.tool} | {r.rank or '-'}{' (miss)' if r.miss else ''} | {', '.join(r.top)} "
            f"| {r.skill or '-'} |"
        )
    return "\n".join(lines)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m evals.findability", description=__doc__.split("\n\n")[0])
    p.add_argument("--cases-dir", default="evals/cases")
    args = p.parse_args(argv)
    from evals.cases import load_cases

    ranks = rank_all(load_cases(args.cases_dir))
    print(table(ranks))
    fail, notes = failures(ranks, load_rules(), load_skill_rules())
    hits = sum(1 for r in ranks if not r.miss)
    print(f"\n{hits} of {len(ranks)} case tools in the top {TOP}")
    for n in notes:
        print("note: " + n)
    for f in fail:
        print("FAIL: " + f)
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
