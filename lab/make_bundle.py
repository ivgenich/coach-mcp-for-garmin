"""The zip the cloud notebook takes (upload it to Kaggle as a dataset, or to Colab / RunPod): the lab code, the
engine files it imports, and the generated data.

  python3 lab/make_bundle.py [--data lab/data] [--no-data] [--out lab/dist/lab_bundle.zip] [--check]

Layout inside the zip mirrors the repo, so lab/plan_cases.py finds ../ext as it does here:

  lab/*.py, lab/agent/*.py, lab/cloud/* (scripts, notebook, requirements), lab/spec.md (no tests)
  lab/data/{cases,train,val,test}.jsonl (+ episodes.jsonl, train_para.jsonl, persona.jsonl, real.jsonl and
                           manifest.json when present)
  ext/<ENGINE_FILES>       the engine and what it imports, standard library only (test_plan_engine.py,
                           ext/tests/ in the repo, goes in beside the engine as ext/test_plan_engine.py; a
                           package's files as <package>/<file>)

ENGINE_FILES is the closure of the lab's imports into ext/ (plan_cases imports plan_engine and the golden cases
in test_plan_engine; reward imports plan_tools for parse_overrides, which pulls in the plan modules and their
helpers). --check recomputes it in a subprocess that runs the whole pipeline on a tiny dataset and fails when
the list here is out of date. test_bundle.py unzips a bundle in an empty folder and runs it with the standard
library only (python -I -S).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import zipfile
from typing import List, Optional, Sequence

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
ENGINE_FILES = (
    "activity_feedback.py",
    "course_profile.py",
    "daily_status/__init__.py",
    "daily_status/assemble.py",
    "daily_status/consts.py",
    "daily_status/explain.py",
    "daily_status/extract.py",
    "daily_status/finish.py",
    "daily_status/notes.py",
    "daily_status/plan.py",
    "daily_status/report.py",
    "daily_status/rules.py",
    "daily_status/text.py",
    "daily_status/v6.py",
    "daily_status/workouts.py",
    "garmin_lists.py",
    "mcp2_compat.py",
    "pg_store.py",
    "plan_bike.py",
    "plan_dto.py",
    "plan_engine/__init__.py",
    "plan_engine/after.py",
    "plan_engine/answer.py",
    "plan_engine/build_core.py",
    "plan_engine/calendar.py",
    "plan_engine/cap.py",
    "plan_engine/checks.py",
    "plan_engine/fill.py",
    "plan_engine/fill_parts.py",
    "plan_engine/history.py",
    "plan_engine/inputs.py",
    "plan_engine/model.py",
    "plan_engine/overrides.py",
    "plan_engine/paces.py",
    "plan_engine/pacing.py",
    "plan_engine/place.py",
    "plan_engine/planners.py",
    "plan_engine/rules.py",
    "plan_engine/samples.py",
    "plan_engine/sessions.py",
    "plan_engine/targets.py",
    "plan_engine/weeks.py",
    "plan_engine/whatif.py",
    "plan_fitness.py",
    "plan_sport_overrides.py",
    "plan_sports.py",
    "plan_store/__init__.py",
    "plan_store/base.py",
    "plan_store/checks.py",
    "plan_store/memory.py",
    "plan_store/pg.py",
    "plan_swim/__init__.py",
    "plan_swim/answers.py",
    "plan_swim/cap.py",
    "plan_swim/checks.py",
    "plan_swim/fill.py",
    "plan_swim/place.py",
    "plan_swim/pool.py",
    "plan_swim/rules.py",
    "plan_swim/sessions.py",
    "plan_swim/week_notes.py",
    "plan_swim/weeks.py",
    "plan_tools/__init__.py",
    "plan_tools/answers.py",
    "plan_tools/build_queue.py",
    "plan_tools/feedback.py",
    "plan_tools/inputs.py",
    "plan_tools/parse.py",
    "plan_tools/service.py",
    "plan_tools/snapshot.py",
    "plan_tools/texts.py",
    "plan_tracking/__init__.py",
    "plan_tracking/config.py",
    "plan_tracking/links.py",
    "plan_tracking/state.py",
    "plan_tri.py",
    "red_flag_days.py",
    "status_common/__init__.py",
    "status_common/base.py",
    "status_common/clock.py",
    "status_common/completion.py",
    "status_common/fetch.py",
    "status_common/garmin.py",
    "test_plan_engine.py",
    "text_hygiene.py",
    "tool_errors/__init__.py",
    "tool_errors/classify.py",
    "tool_errors/redaction.py",
    "tool_errors/texts.py",
    "version.py",
    "wire.py",
)
DATA_FILES = ("cases.jsonl", "train.jsonl", "val.jsonl", "test.jsonl")
OPTIONAL_DATA = ("episodes.jsonl", "train_para.jsonl", "persona.jsonl", "real.jsonl", "manifest.json")
CODE_DIRS = ("", "agent", "cloud")
CODE_EXT = (".py", ".ipynb", ".txt", ".md")

# run by --check in a fresh interpreter: the whole pipeline on a tiny dataset, then the ext files it imported
_PROBE = r"""
import os, sys, json
lab = sys.argv[1]
sys.path[:0] = [lab, os.path.join(lab, "cloud")]
import build_dataset as bd, variations as va, evaluate, prompting, common, paraphrase
import train_sft, train_grpo, predict, agent_eval
from agent import run, episodes
rows, specs = bd.build({"train": 4, "val": 2, "test": 6}, n_variants=8, n_test_cases=2, n_val_cases=2)
cases = {s["case_id"]: va.case_from_spec(s) for s in specs}
run.run_all(episodes.build_episodes(rows["test"], cases, 5), cases, run.oracle)
evaluate.evaluate_single(rows["test"], cases, evaluate.policy("oracle"))
f = common.make_reward_func(cases)
r = common.grpo_records(rows["train"])
f(completions=[x["expected_json"] for x in r], case_id=[x["case_id"] for x in r], expected_json=[x["expected_json"] for x in r])
ext = os.path.abspath(os.path.join(lab, "..", "ext"))
rel = [os.path.relpath(os.path.abspath(m.__file__), ext).replace(os.sep, "/") for m in list(sys.modules.values())
       if getattr(m, "__file__", None) and os.path.abspath(m.__file__).startswith(ext)]
print(json.dumps(sorted(r[len("tests/"):] if r.startswith("tests/") else r for r in rel)))
"""


def imported_engine_files(lab: str = HERE, python: str = sys.executable) -> List[str]:
    out = subprocess.run([python, "-I", "-c", _PROBE, lab], capture_output=True, text=True, check=True)
    return json.loads(out.stdout.strip().splitlines()[-1])


def engine_source(name: str) -> str:
    """The repo file of an ENGINE_FILES entry: a test module is in ext/tests/, the zip keeps it in ext/."""
    return os.path.join(REPO, "ext", *(("tests",) if name.startswith("test_") else ()), name)


def code_files(lab: str = HERE) -> List[str]:
    """The lab's code, relative to the repo (not the tests: some read ext/tests/fixtures, which the bundle leaves
    out)."""
    out = []
    for sub in CODE_DIRS:
        folder = os.path.join(lab, sub)
        for name in sorted(os.listdir(folder)):
            if name.endswith(CODE_EXT) and not name.startswith("test_") and os.path.isfile(os.path.join(folder, name)):
                out.append(os.path.relpath(os.path.join(folder, name), REPO))
    return out


START_FILES = ("adapter_model.safetensors", "adapter_config.json")


def start_members(results_zip: str) -> List[tuple]:
    """(bytes, arcname) of run 1's LoRA adapters (results.zip's runs/{sft,grpo}/adapter) as lab/start/<stage>/adapter,
    the starting point of lab_run2.ipynb."""
    out = []
    with zipfile.ZipFile(results_zip) as z:
        names = set(z.namelist())
        for stage in ("sft", "grpo"):
            for f in START_FILES:
                src = f"runs/{stage}/adapter/{f}"
                if src not in names:
                    raise SystemExit(f"{results_zip} has no {src}")
                out.append((z.read(src), f"lab/start/{stage}/adapter/{f}"))
    return out


def make(out: str, data: Optional[str] = os.path.join(HERE, "data"), start: Optional[str] = None) -> List[str]:
    """Write the zip; the list of paths in it."""
    members = [(os.path.join(REPO, p), p) for p in code_files()]
    members += [(engine_source(f), f"ext/{f}") for f in ENGINE_FILES]
    if data is not None:
        missing = [f for f in DATA_FILES if not os.path.exists(os.path.join(data, f))]
        if missing:
            raise SystemExit(f"no {', '.join(missing)} in {data}: run lab/build_dataset.py first (or --no-data)")
        members += [
            (os.path.join(data, f), f"lab/data/{f}")
            for f in DATA_FILES + OPTIONAL_DATA
            if os.path.exists(os.path.join(data, f))
        ]
    extra = start_members(start) if start else []
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for src, arc in members:
            z.write(src, arc)
        for blob, arc in extra:
            z.writestr(arc, blob)
    return [arc for _src, arc in members] + [arc for _b, arc in extra]


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--data", default=os.path.join(HERE, "data"))
    ap.add_argument("--no-data", action="store_true")
    ap.add_argument("--out", default=os.path.join(HERE, "dist", "lab_bundle.zip"))
    ap.add_argument("--check", action="store_true", help="only check ENGINE_FILES against the real imports")
    ap.add_argument(
        "--start", default="", help="run 1's results.zip: its LoRA adapters go in as lab/start/ (for lab_run2.ipynb)"
    )
    args = ap.parse_args(argv)
    if args.check:
        found = imported_engine_files()
        if sorted(found) != sorted(ENGINE_FILES):
            print(f"ENGINE_FILES is out of date: the lab imports {found}", file=sys.stderr)
            return 1
        print(f"ENGINE_FILES matches the imports ({len(found)} files)")
        return 0
    members = make(args.out, None if args.no_data else args.data, args.start or None)
    size = os.path.getsize(args.out) / 1e6
    print(f"wrote {args.out}: {len(members)} files, {size:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
