"""SFT records for the agent task (run 2): the scripted oracle (agent/run.py) plays episodes built from TRAIN rows,
and every one of its turns becomes one prompt-completion record in the text protocol the agent eval uses
(run.text_messages, run.TextPolicy): prompt = the chat so far, completion = the oracle's next action as one JSON
object. No model output is used (in particular no Claude output): the oracle is code that reads the label.

  python3 lab/agent/sft_data.py --data lab/data --rows train.jsonl [--rows more.jsonl ...] [--n 500] [--seed 0] \
      [--out lab/data/agent_sft.jsonl]

The records are in train_sft.py's format ({"prompt", "completion", "chat_template_kwargs"}); train_sft.py
--extra-records reads them. Rows of the held-out families (build_dataset.TEST_FAMILIES) and of the test split are
refused, so the agent eval's episodes (built from test.jsonl) never share a plan with these.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Dict, List, Mapping, Optional, Sequence

LAB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if LAB not in sys.path:
    sys.path.insert(0, LAB)

from agent import env as ag  # noqa: E402
from agent import run  # noqa: E402
from agent.episodes import build_episodes  # noqa: E402

CHAT_TEMPLATE_KWARGS: Dict[str, Any] = {"enable_thinking": False}  # as lab/cloud/common.py


def action_text(action: Mapping[str, Any]) -> str:
    """An action as the text protocol writes it (run.text_messages renders earlier assistant turns the same way)."""
    body = (
        {"final": action.get("text", "")}
        if action["type"] == "final"
        else {"tool": action.get("name"), "input": action.get("input")}
    )
    return json.dumps(body, ensure_ascii=False)


def transcript_records(messages: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """One record per assistant turn of a neutral transcript (run.run_episode's "messages")."""
    out = []
    for k, m in enumerate(messages):
        if m["role"] != "assistant":
            continue
        prompt = run.text_messages(messages[:k], ag.TOOLS)
        out.append(
            {
                "prompt": prompt,
                "completion": [{"role": "assistant", "content": action_text(m["action"])}],
                "chat_template_kwargs": dict(CHAT_TEMPLATE_KWARGS),
            }
        )
    return out


def check_rows(rows: Sequence[Mapping[str, Any]]) -> None:
    import build_dataset as bd

    bad = [
        r["id"]
        for r in rows
        if r.get("split") == "test"
        or any(str(r["case_id"]).startswith(f) or (r.get("meta") or {}).get("base") == f for f in bd.TEST_FAMILIES)
    ]
    if bad:
        raise SystemExit(f"agent SFT data must come from train rows only; got {len(bad)} others, e.g. {bad[:3]}")


def build(rows: Sequence[Mapping[str, Any]], cases: Mapping[str, Any], n: int, seed: int = 0) -> Dict[str, Any]:
    """{"records", "episodes", "report"}: the oracle's episodes on the rows and their records."""
    check_rows(rows)
    episodes = build_episodes(rows, cases, n, seed)
    out = run.run_all(episodes, cases, run.oracle, "oracle")
    if out["report"]["success_rate"] != 1.0 or out["report"]["violations"]:
        raise SystemExit(f"the oracle must be perfect on its own training episodes: {out['report']}")
    records = [rec for t in out["transcripts"] for rec in transcript_records(t)]
    return {"records": records, "episodes": episodes, "report": out["report"]}


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--data", default=os.path.join(LAB, "data"))
    ap.add_argument("--rows", action="append", default=[], help="row files in --data (or paths); default train.jsonl")
    ap.add_argument("--n", type=int, default=500, help="episodes")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    import build_dataset as bd

    rows: List[Dict[str, Any]] = []
    for f in args.rows or ["train.jsonl"]:
        path = f if os.path.dirname(f) else os.path.join(args.data, f)
        with open(path, encoding="utf-8") as fh:
            rows += [json.loads(line) for line in fh if line.strip()]
    cases = bd.load_cases(os.path.join(args.data, "cases.jsonl"))
    res = build(rows, cases, args.n, args.seed)
    out = args.out or os.path.join(args.data, "agent_sft.jsonl")
    with open(out, "w", encoding="utf-8") as fh:
        for r in res["records"]:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    kinds: Dict[str, int] = {}
    for e in res["episodes"]:
        kinds[e.kind] = kinds.get(e.kind, 0) + 1
    print(f"wrote {len(res['records'])} records from {len(res['episodes'])} oracle episodes {kinds} to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
