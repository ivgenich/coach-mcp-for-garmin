"""Base cases for the plan-edit task (the run golden plans) and the compact plan summary the model sees.

A case is the inputs and the Garmin snapshot of one golden athlete (GOLDEN in ext/tests/test_plan_engine.py). The
module imports that test file for them: the import is cheap (about 0.1 s, standard library only) and has no
side effect, except that it rewrites the golden fixtures when PLAN_GOLDEN_WRITE=1, so it refuses to run then.
test_reward checks that every case still builds the stored fixture (ext/tests/fixtures/plan/*.json, content_hash).

summarize(plan) renders the summary described in lab/spec.md.
"""

from __future__ import annotations

import dataclasses
import json
import os
import sys
from typing import Any, Dict, List, Mapping, Optional, Sequence

HERE = os.path.dirname(os.path.abspath(__file__))
EXT = os.path.join(os.path.dirname(HERE), "ext")
# test_plan_engine is in ext/tests/ here; the bundle (make_bundle.py) carries it in ext/ beside the engine.
EXT_TESTS = os.path.join(EXT, "tests")
for _folder in (EXT_TESTS, EXT):
    if os.path.isdir(_folder) and _folder not in sys.path:
        sys.path.insert(0, _folder)

if os.environ.get("PLAN_GOLDEN_WRITE") == "1":  # importing test_plan_engine would rewrite the fixtures
    raise RuntimeError("lab: unset PLAN_GOLDEN_WRITE before importing plan_cases")

import plan_engine as pe  # noqa: E402
import test_plan_engine as tpe  # noqa: E402

FIXTURES = os.path.join(EXT_TESTS, "fixtures", "plan")


@dataclasses.dataclass(frozen=True)
class PlanCase:
    case_id: str
    inputs: pe.PlanInputs
    snap: pe.Snapshot
    note: str = ""


def _is_run_plan(inputs: pe.PlanInputs) -> bool:
    return inputs.sport == "run" and not inputs.plan_sports


def load_cases() -> Dict[str, PlanCase]:
    """The run golden plans (G1-G8 today), by id, in GOLDEN's order."""
    return {
        name: PlanCase(name, c["inputs"], c["snapshot"], c["note"])
        for name, c in tpe.GOLDEN.items()
        if _is_run_plan(c["inputs"])
    }


def build(case: PlanCase, overrides: Sequence[pe.Override] = ()) -> Dict[str, Any]:
    """The plan of `case` with `overrides` (no what-if variants: they are not part of the effect and cost 5x)."""
    inputs = dataclasses.replace(case.inputs, overrides=tuple(overrides))
    return pe.build_plan(inputs, case.snap, what_if_runs=False)


def _week_label(w: Mapping[str, Any]) -> str:
    label = w["phase"]
    if w["kind"] not in ("normal", w["phase"], "week0"):
        label += "/" + w["kind"]
    return label


def _session_text(s: Mapping[str, Any], b_kinds: Mapping[str, str]) -> str:
    text = f"{s['weekday']} {s['date']} "
    if s["role"] == "b_race":
        text += f"B-race {b_kinds.get(s['date'], '')}".rstrip()
    else:
        text += f"{s['role']} {s['km']:g}"
    if s["key"] != pe.session_key(pe.dt.date.fromisoformat(s["date"]), s["key"].rsplit("-", 1)[1]):
        text += f" [{s['key']}]"  # a moved session keeps the key of the day it was planned on
    return text


def summarize(plan: Mapping[str, Any], case_id: Optional[str] = None, today: Optional[pe.dt.date] = None) -> str:
    """The compact plan summary of lab/spec.md: a header (race, today, rest days, long-run day, B races), then
    one line per week: number, Monday, phase, planned km, and each session as weekday, date, role and km."""
    inp, race = plan["inputs"], plan["race"]
    race_day = pe.dt.date.fromisoformat(race["date"])
    head = (
        f"plan {case_id + ': ' if case_id else ''}run {race['distance']} race {race['date']} "
        f"({pe.WEEKDAYS[race_day.weekday()]})"
    )
    if race.get("goal_time"):
        head += f", goal {race['goal_time']}"
    if today is not None:
        head += f"; today {today.isoformat()}"
    lines = [
        head,
        f"rest days {','.join(inp['rest_days']) or 'none'}; long run {inp['long_run_day']}"
        + "".join(f"; B race {b['date']} {b['kind']}" for b in inp["b_races"]),
    ]
    lines.append("each session's key is YYYYMMDD-run of its date unless shown in [ ]")
    b_kinds = {b["date"]: b["kind"] for b in inp["b_races"]}
    for w in plan["weeks"]:
        sessions = "; ".join(_session_text(s, b_kinds) for s in w["sessions"])
        lines.append(f"W{w['week']} {w['start']} {_week_label(w)} {w['planned_km']:g}km: {sessions}")
    return "\n".join(lines)


def case_summary(case: PlanCase) -> str:
    return summarize(build(case), case.case_id, case.snap.today)


SPEC = os.path.join(HERE, "spec.md")


def _spec_block(marker: str) -> str:
    """The fenced block after `<!-- marker -->` in spec.md."""
    with open(SPEC, encoding="utf-8") as fh:
        text = fh.read()
    start = text.index(f"<!-- {marker} -->")
    body = text[text.index("```", start) + 3 :]
    return body[body.index("\n") + 1 : body.index("```")].rstrip("\n")


def spec_examples() -> List[Dict[str, Any]]:
    """The hand-made examples of spec.md (c): {id, case, request, expected, alt?, why?}."""
    return [json.loads(line) for line in _spec_block("examples").splitlines() if line.strip()]


def spec_summary(case_id: str = "G1") -> str:
    return _spec_block(f"summary:{case_id}")


if __name__ == "__main__":  # print a case's summary: python3 lab/plan_cases.py G1
    cases = load_cases()
    print(case_summary(cases[sys.argv[1] if len(sys.argv) > 1 else "G1"]))
