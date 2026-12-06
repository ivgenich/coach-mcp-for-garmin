"""Agent episodes with the small model as the policy (lab/README.md step 6b), in the notebook.

  python lab/cloud/agent_eval.py --model runs/grpo/merged [--adapter DIR] --data lab/data \
      [--episodes lab/data/episodes.jsonl | --n 60] [--limit 0] [--name grpo] --out reports/agent-grpo.json \
      [--mlruns mlruns]

The model plays lab/agent/env.py through agent.run.TextPolicy (one JSON object per turn); the report has the
same metrics as the Claude baseline (agent/score.py), so the two compare directly.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Optional, Sequence

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common
from agent import run as agent_run
from agent.episodes import Episode, build_episodes


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--model", required=True)
    ap.add_argument("--adapter", default=None)
    ap.add_argument("--data", default=os.path.join(common.LAB, "data"))
    ap.add_argument("--episodes", default="")
    ap.add_argument("--n", type=int, default=60)
    ap.add_argument("--limit", type=int, default=0, help="only the first N episodes (smoke runs)")
    ap.add_argument("--name", default="", help="the run's name (default: the model folder's name)")
    ap.add_argument("--max-new-tokens", type=int, default=256)
    ap.add_argument("--out", required=True)
    ap.add_argument("--mlruns", default="mlruns")
    args = ap.parse_args(argv)
    cases = common.load_cases(args.data)
    if args.episodes:
        episodes = [Episode.from_json(d) for d in common.read_jsonl(args.episodes)]
    else:
        episodes = build_episodes(common.read_jsonl(os.path.join(args.data, "test.jsonl")), cases, args.n)
    if args.limit:
        episodes = episodes[: args.limit]
    model, tok = common.load_model(args.model, args.adapter)
    batch_generate = common.make_generate(model, tok, max_new_tokens=args.max_new_tokens)
    policy = agent_run.TextPolicy(lambda msgs: batch_generate([msgs])[0])
    name = args.name or os.path.basename(os.path.normpath(args.model))
    out = agent_run.run_all(episodes, cases, lambda ep: policy, name)
    print(agent_run.sc.text_report(out["report"]))
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1, ensure_ascii=False)
    if common.setup_mlflow(args.mlruns):
        import mlflow  # type: ignore[import-not-found]

        with mlflow.start_run(run_name=f"agent-eval-{name}"):
            mlflow.log_metrics(
                {
                    k: float(v)
                    for k, v in out["report"].items()
                    if isinstance(v, (int, float)) and not isinstance(v, bool)
                }
            )
            mlflow.log_artifact(args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
