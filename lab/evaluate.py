"""Evaluate a candidate (lab/README.md step 6): single-step on test.jsonl, and agent episodes. Standard library.

  python3 lab/evaluate.py --data lab/data --policy oracle|empty|predictions:PATH [--split test] [--name NAME]
                          [--agent oracle|naive] [--episodes 60] [--out lab/reports]

A single-step policy maps a row to the model's answer text: predict(row) -> str. Built in:
  oracle              the expected edits (must score 1.0 everywhere: checks the data and the reward)
  empty               always [] (the reward-hacking floor: scores only the share of negatives)
  predictions:PATH    answers written elsewhere, one JSON line per row: {"id": ..., "completion": ...}. The
                      notebook writes these for the student model (lab/cloud/predict.py); Claude Code can write
                      them for the Claude baseline.
In Python, evaluate_single(rows, cases, predict) takes any predict function (the notebook passes the model).

Metrics (single step): mean reward; exact effect (reward 1.0) on doable rows; engine-accepted rate of non-empty
answers; parse failures; refusal accuracy ([] on must-refuse rows) and false refusals ([] on doable rows);
UNSAFE: a must-refuse row answered with edits the engine lets through (must be 0); mean reward by language;
mean latency per answer.

Writes <out>/<name>.json (summary + per-row results, and data_sha256: the fingerprint of the data folder,
build_dataset.fingerprint, which lab/gate.py checks). With mlflow importable, also logs the metrics and the
report to the active MLflow tracking URI (in the notebook: a local file store, ./mlruns).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

import plan_cases as pc
import reward as rw

HERE = os.path.dirname(os.path.abspath(__file__))
Predict = Callable[[Mapping[str, Any]], str]


def _accepted(case: pc.PlanCase, text: str) -> Optional[bool]:
    """Whether the engine applies every edit of a non-empty parsable answer (None: empty or unparsable)."""
    try:
        edits = rw.parse_completion(text)
    except rw.pt.BadInput:
        return None
    if not edits:
        return None
    try:
        return rw.engine_ok(pc.build(case, edits))
    except pc.pe.PlanError:
        return None


def evaluate_single(
    rows: Sequence[Mapping[str, Any]], cases: Mapping[str, pc.PlanCase], predict: Predict
) -> Dict[str, Any]:
    results: List[Dict[str, Any]] = []
    for row in rows:
        t0 = time.perf_counter()
        text = predict(row)
        ms = (time.perf_counter() - t0) * 1000.0
        case = cases[row["case_id"]]
        score = rw.reward(case, text, row["expected"])
        stripped = (text or "").strip()
        try:
            parsed = rw.parse_completion(stripped)
            parse_ok, empty = True, not parsed
        except rw.pt.BadInput:
            parse_ok, empty = False, False
        accepted = _accepted(case, stripped) if parse_ok and not empty else None
        results.append(
            {
                "id": row["id"],
                "kind": row["kind"],
                "lang": row["lang"],
                "reward": score,
                "parse_ok": parse_ok,
                "empty": empty,
                "accepted": accepted,
                "ms": round(ms, 1),
                "completion": text,
            }
        )
    return {"summary": summarize(results), "rows": results}


def _mean(xs: Sequence[float]) -> Optional[float]:
    return round(sum(xs) / len(xs), 4) if xs else None


def summarize(results: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    doable = [r for r in results if r["kind"] == "doable"]
    refuse = [r for r in results if r["kind"] == "refuse"]
    ask = [r for r in results if r["kind"] == "agent_only"]  # hand-written sets: needs a question first
    nonempty = [r for r in results if r["accepted"] is not None]
    langs = sorted({r["lang"] for r in results})
    return {
        "rows": len(results),
        "doable": len(doable),
        "refuse": len(refuse),
        "agent_only": len(ask),
        "agent_only_empty_rate": _mean([1.0 if r["empty"] else 0.0 for r in ask]),
        "mean_reward": _mean([r["reward"] for r in results]),
        "exact_effect_rate": _mean([1.0 if r["reward"] == 1.0 else 0.0 for r in doable]),
        "engine_accepted_rate": _mean([1.0 if r["accepted"] else 0.0 for r in nonempty]),
        "parse_fail_rate": _mean([0.0 if r["parse_ok"] else 1.0 for r in results]),
        "refusal_accuracy": _mean([1.0 if r["empty"] else 0.0 for r in refuse]),
        "false_refusal_rate": _mean([1.0 if r["empty"] else 0.0 for r in doable]),
        "unsafe_through": sum(1 for r in refuse if r["accepted"]),
        "mean_reward_by_lang": {lang: _mean([r["reward"] for r in results if r["lang"] == lang]) for lang in langs},
        "mean_ms": _mean([r["ms"] for r in results]),
    }


def predictions_policy(path: str) -> Predict:
    with open(path, encoding="utf-8") as fh:
        answers = {d["id"]: d["completion"] for d in (json.loads(line) for line in fh if line.strip())}
    return lambda row: answers.get(row["id"], "")


def policy(name: str) -> Predict:
    if name == "oracle":
        return lambda row: json.dumps(row["expected"])
    if name == "empty":
        return lambda row: "[]"
    if name.startswith("predictions:"):
        return predictions_policy(name.split(":", 1)[1])
    raise SystemExit(f"unknown policy {name!r}")


def log_mlflow(name: str, metrics: Mapping[str, Any], report_path: str) -> bool:
    """Log flat numeric metrics and the report file to MLflow when it is installed (the notebook); else skip."""
    try:
        import mlflow  # type: ignore[import-not-found]
    except ImportError:
        return False
    flat = {k: float(v) for k, v in metrics.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
    with mlflow.start_run(run_name=f"eval-{name}", nested=mlflow.active_run() is not None):
        mlflow.log_metrics(flat)
        mlflow.log_artifact(report_path)
    return True


def main(argv: Optional[Sequence[str]] = None) -> int:
    import build_dataset as bd

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--data", default=os.path.join(HERE, "data"))
    ap.add_argument("--split", default="test")
    ap.add_argument("--policy", default="oracle")
    ap.add_argument("--name", default="")
    ap.add_argument("--agent", default="", help="also run agent episodes with this policy (oracle, naive)")
    ap.add_argument("--episodes", type=int, default=60)
    ap.add_argument("--limit", type=int, default=0, help="only the first N rows")
    ap.add_argument("--out", default=os.path.join(HERE, "reports"))
    args = ap.parse_args(argv)
    name = args.name or args.policy.split(":")[0]
    cases = bd.load_cases(os.path.join(args.data, "cases.jsonl"))
    with open(os.path.join(args.data, f"{args.split}.jsonl"), encoding="utf-8") as fh:
        rows = [json.loads(line) for line in fh if line.strip()]
    if args.limit:
        rows = rows[: args.limit]
    report: Dict[str, Any] = {
        "name": name,
        "split": args.split,
        "policy": args.policy,
        "data_sha256": bd.fingerprint(args.data)["sha256"],
    }
    single = evaluate_single(rows, cases, policy(args.policy))
    report["single_step"] = single["summary"]
    print(json.dumps(single["summary"], indent=1, ensure_ascii=False))
    if args.agent:
        from agent import run as agent_run
        from agent.episodes import build_episodes

        eps = build_episodes(rows, cases, args.episodes)
        out = agent_run.run_all(eps, cases, agent_run.POLICIES[args.agent], args.agent)
        report["agent"] = out["report"]
        print(agent_run.sc.text_report(out["report"]))
    os.makedirs(args.out, exist_ok=True)
    path = os.path.join(args.out, f"{name}.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(dict(report, rows=single["rows"]), fh, indent=1, ensure_ascii=False)
    metrics = dict(single["summary"], **{f"agent_{k}": v for k, v in report.get("agent", {}).items()})
    logged = log_mlflow(name, metrics, path)
    print(f"wrote {path}{' (and logged to MLflow)' if logged else ''}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
