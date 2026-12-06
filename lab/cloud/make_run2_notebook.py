"""Writes lab/cloud/lab_run2.ipynb, the follow-up run, from lab_pipeline.ipynb's setup cells plus the run-2 stages
below (so the install, GPU check and bundle code stay one copy). Standard library.

  python3 lab/cloud/make_run2_notebook.py [--check]

Run 2 starts from run 1's GRPO model (base + the SFT and GRPO adapters from results.zip, put into the bundle by
make_bundle.py --start) and targets run 1's two gaps:
  - the agent: SFT on the oracle's multi-turn episodes over TRAIN plans (agent/sft_data.py), in the text protocol
    the agent eval uses;
  - casual wording: paraphrases in texting style (paraphrase.py --style casual), more must-refuse rows;
plus a replay sample of template rows (so the single-step skill is kept) and GRPO only on the rows the new model
still gets wrong (train_grpo.py --hard-preds). --check fails when the notebook on disk is out of date.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "lab_pipeline.ipynb")
OUT = os.path.join(HERE, "lab_run2.ipynb")

INTRO = """# Plan-edit lab, run 2: agent episodes + casual wording, from run 1's model

Run 1 (lab_pipeline.ipynb) reached 0.96 on the generated test split but 0.51 on the persona set (casual
wording, weak refusals) and 0 of 60 agent episodes (it never learned the multi-turn tool protocol). This run
starts from run 1's GRPO model and trains on:

- **agent episodes:** the scripted oracle (code, not a model) playing the offline plan tools on TRAIN plans; every
  turn becomes one SFT example in the same text protocol the agent eval uses;
- **casual paraphrases:** texting-style rewordings by the open paraphraser (never Claude), 30% must-refuse;
- **replay:** a sample of template rows, so the single-step skill is kept;
- then **GRPO only on the rows the new model still gets wrong**.

The test split, the persona set and the 60 agent episodes stay held out (other plans; the persona set is never
used for training or for the paraphraser's prompts).

**Cost:** about 4 h on an A40 / 24 GB GPU (~$2.50 at $0.60/h). Upload `lab_bundle.zip` (built with
`make_bundle.py --start results.zip`) to `/workspace`, run all cells, download `results2.zip`, then
**terminate** the pod.
"""

STAGES = r'''# Run-2 stages, shared by the smoke run and the full run
import random
TIMES = {}
START_ADAPTERS = ["lab/start/sft/adapter", "lab/start/grpo/adapter"]
assert all(os.path.isfile(f"{a}/adapter_model.safetensors") for a in START_ADAPTERS), \
    "the bundle has no run-1 adapters: build it with make_bundle.py --start results.zip"

def config(smoke):
    if smoke:
        return dict(name="smoke", runs="smoke/runs", reports="smoke/reports", experiment="plan-edit-run2-smoke",
                    limit=16, casual_n=24, agent_n=10, replay=32, pool_train=16, val_limit=16, sft_steps=6,
                    eval_steps=3, save_steps=3, grpo_steps=2, grpo_rows=16, grpo_save=2, episodes=3,
                    para_batch=16, sft_batch=2, sft_accum=4, grpo_gens=8, grpo_batch=8, grpo_accum=4, pred_batch=16)
    return dict(name="full", runs="runs", reports="reports", experiment="plan-edit-run2", limit=0, casual_n=4000,
                agent_n=500, replay=800, pool_train=600, val_limit=200, sft_steps=-1, eval_steps=100,
                save_steps=100, grpo_steps=120, grpo_rows=960, grpo_save=40, episodes=60, para_batch=16,
                sft_batch=4, sft_accum=4, grpo_gens=8, grpo_batch=8, grpo_accum=4, pred_batch=16)

def timed(c, label, fn, *args):
    os.environ["MLFLOW_EXPERIMENT_NAME"] = c["experiment"]
    t0 = time.time()
    try:
        return fn(c, *args)
    finally:
        TIMES[f"{c['name']}/{label}"] = round((time.time() - t0) / 60, 1)
        print(f"--- {c['name']}/{label}: {TIMES[c['name'] + '/' + label]} min", flush=True)

SPLITS = ["test"] + [s for s in ("persona", "real") if os.path.exists(f"lab/data/{s}.jsonl")]

def report_name(name, split):
    return name if split == "test" else f"{name}-{split}"

def read_jsonl(path):
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]

def write_jsonl(path, rows):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")

def predict_and_score(c, model, name):
    for split in SPLITS:
        rn = report_name(name, split)
        pred = f"{c['reports']}/pred-{rn}.jsonl"
        run("lab/cloud/predict.py", "--model", model, "--data", "lab/data", "--split", split,
            "--batch", c["pred_batch"], "--limit", c["limit"], "--out", pred)
        run("lab/evaluate.py", "--data", "lab/data", "--split", split, "--policy", f"predictions:{pred}",
            "--name", rn, "--limit", c["limit"], "--out", c["reports"])

def agent(c, name, model):
    run("lab/cloud/agent_eval.py", "--model", model, "--name", f"{c['name']}-{name}", "--data", "lab/data",
        "--episodes", "lab/data/episodes.jsonl", "--limit", c["episodes"],
        "--out", f"{c['reports']}/agent-{name}.json", "--mlruns", "mlruns")

def start(c):
    """Run 1's GRPO model, rebuilt, scored again (the agent eval's tool lines now carry the edit kinds, so its
    agent score is re-measured here before any new training)."""
    model = f"{c['runs']}/start/merged"
    run("lab/cloud/merge_start.py", "--model", STUDENT_MODEL, *sum((["--adapter", a] for a in START_ADAPTERS), []),
        "--out", model)
    predict_and_score(c, model, "start")
    agent(c, "start", model)

def data(c):
    """Casual paraphrases (split by template row: 75% for SFT, 25% for the GRPO pool), oracle agent episodes,
    the replay sample and the GRPO pool."""
    casual = f"{c['runs']}/casual.jsonl"
    run("lab/cloud/paraphrase.py", "--model", PARAPHRASE_MODEL, "--data", "lab/data", "--n", c["casual_n"],
        "--batch", c["para_batch"], "--style", "casual", "--he-share", 0.35, "--refuse-share", 0.3,
        "--only-new", "--seed", 2, "--out", casual)
    rows = read_jsonl(casual)
    rng = random.Random("run2-split")
    templates = sorted({r["meta"]["template"] for r in rows})
    pool_t = set(rng.sample(templates, k=len(templates) // 4))
    casual_sft = [r for r in rows if r["meta"]["template"] not in pool_t]
    casual_pool = [r for r in rows if r["meta"]["template"] in pool_t]
    write_jsonl(f"{c['runs']}/casual_sft.jsonl", casual_sft)
    train = read_jsonl("lab/data/train.jsonl")
    rng.shuffle(train)
    replay, rest = train[:c["replay"]], train[c["replay"]:]
    write_jsonl(f"{c['runs']}/replay.jsonl", replay)
    write_jsonl("lab/data/pool.jsonl", casual_pool + rest[:c["pool_train"]])   # predict.py reads lab/data/<split>
    run("lab/agent/sft_data.py", "--data", "lab/data", "--rows", "train.jsonl",
        "--rows", f"{c['runs']}/casual_sft.jsonl", "--n", c["agent_n"], "--out", f"{c['runs']}/agent_sft.jsonl")
    print(f"casual kept {len(rows)}: {len(casual_sft)} for SFT, {len(casual_pool)} for the GRPO pool; "
          f"replay {len(replay)}")

def sft2(c):
    out = f"{c['runs']}/sft2"
    run("lab/cloud/train_sft.py", "--model", f"{c['runs']}/start/merged", "--data", "lab/data",
        "--train-file", f"{c['runs']}/casual_sft.jsonl", "--train-file", f"{c['runs']}/replay.jsonl",
        "--extra-records", f"{c['runs']}/agent_sft.jsonl", "--val-limit", c["val_limit"], "--out", out,
        "--epochs", 1, "--max-steps", c["sft_steps"], "--lr", 1e-4, "--max-len", 3072, "--batch", c["sft_batch"],
        "--grad-accum", c["sft_accum"], "--eval-steps", c["eval_steps"], "--save-steps", c["save_steps"],
        "--mlruns", "mlruns")
    predict_and_score(c, f"{out}/merged", "sft2")

def grpo2(c):
    out = f"{c['runs']}/grpo2"
    pred = f"{c['reports']}/pred-pool.jsonl"
    run("lab/cloud/predict.py", "--model", f"{c['runs']}/sft2/merged", "--data", "lab/data", "--split", "pool",
        "--batch", c["pred_batch"], "--out", pred)
    run("lab/cloud/train_grpo.py", "--model", f"{c['runs']}/sft2/merged", "--data", "lab/data", "--out", out,
        "--train-file", "pool.jsonl", "--hard-preds", pred, "--keep-solved", 0.15, "--rows", c["grpo_rows"],
        "--max-steps", c["grpo_steps"], "--num-generations", c["grpo_gens"], "--batch", c["grpo_batch"],
        "--grad-accum", c["grpo_accum"], "--save-steps", c["grpo_save"], "--mlruns", "mlruns")
    predict_and_score(c, f"{out}/merged", "grpo2")

def agents(c):
    for name in ("sft2", "grpo2"):
        model = f"{c['runs']}/{name}/merged"
        if os.path.isdir(model):
            agent(c, name, model)
'''

SMOKE = '''if RUN_SMOKE:
    S = config(smoke=True)
    shutil.rmtree("smoke", ignore_errors=True)
    for label, fn in (("start", start), ("data", data), ("sft2", sft2), ("grpo2", grpo2), ("agents", agents)):
        timed(S, label, fn)
    for m in ("start", "sft2", "grpo2"):
        for s in SPLITS:
            assert os.path.exists(f"smoke/reports/{report_name(m, s)}.json"), f"smoke wrote no {m} on {s}"
        assert os.path.exists(f"smoke/reports/agent-{m}.json"), f"smoke wrote no agent-{m}"
    shutil.rmtree("smoke/runs")
    print(f"SMOKE OK in {sum(v for k, v in TIMES.items() if k.startswith('smoke/')):.0f} min: the full run can start")
F = config(smoke=False)'''

RESULTS = '''os.makedirs("reports", exist_ok=True)
with open("reports/run_info.json", "w") as fh:
    json.dump({"run": 2, "gpu": GPU, "gpu_gb": round(GPU_GB), "student": STUDENT_MODEL,
               "start": "run 1 grpo (base + sft + grpo adapters)", "paraphraser": PARAPHRASE_MODEL,
               "settings": F, "versions": VERSIONS, "python": sys.version.split()[0], "minutes": TIMES}, fh, indent=1)
with zipfile.ZipFile("results2.zip", "w", zipfile.ZIP_DEFLATED) as z:
    for pattern in ("reports/**/*", "mlruns/**/*", "runs/sft2/adapter/**/*", "runs/grpo2/adapter/**/*",
                    "runs/casual.jsonl", "runs/agent_sft.jsonl", "lab/data/pool.jsonl", "smoke/reports/**/*"):
        for path in glob.glob(pattern, recursive=True):
            if os.path.isfile(path):
                z.write(path)
print("results2.zip: %.1f MB" % (os.path.getsize("results2.zip") / 1e6))
for f in sorted(glob.glob("reports/*.json")):
    r = json.load(open(f))
    s = r.get("single_step") or r.get("report") or {}
    keys = ("mean_reward", "exact_effect_rate", "refusal_accuracy", "unsafe_through", "success_rate", "violations")
    if s:
        print(os.path.basename(f), {k: s.get(k) for k in keys if k in s})
print("minutes per stage:", TIMES)
# RunPod: download results2.zip now, then TERMINATE the pod (a stopped pod still bills its disk).'''


JOIN = r'''# (a) Rejoin the bundle when it was uploaded in parts (a browser upload of ~10 MB at a time): lab_bundle.zip.part-*
# plus lab_bundle.zip.sha256, written by `split -b 9500000 lab_bundle.zip lab_bundle.zip.part-`
import glob
import hashlib
import os
for d in ("/workspace", "/", "/content", os.getcwd()):
    parts = sorted(glob.glob(os.path.join(d, "lab_bundle.zip.part-*")))
    target = os.path.join(d, "lab_bundle.zip")
    if parts and not os.path.exists(target):
        h = hashlib.sha256()
        with open(target + ".tmp", "wb") as out:
            for p in parts:
                with open(p, "rb") as fh:
                    b = fh.read()
                h.update(b)
                out.write(b)
        want = open(os.path.join(d, "lab_bundle.zip.sha256")).read().split()[0]
        assert h.hexdigest() == want, f"bundle parts do not match lab_bundle.zip.sha256 ({len(parts)} parts)"
        os.replace(target + ".tmp", target)
        print(f"joined {len(parts)} parts into {target}")
'''


def setup_cells(src: dict) -> list:
    """lab_pipeline.ipynb's settings, install and unpack cells, with run 2's switches."""
    cells = src["cells"]
    settings = "".join(cells[1]["source"])
    old = ("RUN_BASELINE, RUN_PARAPHRASE, RUN_SFT, RUN_GRPO, RUN_AGENT_EVAL = True, True, True, True, True\n"
           "GRPO_RESUME = False                                 # True: continue GRPO from its last checkpoint "
           "(runs/grpo)\n")
    assert old in settings, "lab_pipeline.ipynb's settings cell changed: update make_run2_notebook.py"
    settings = settings.replace(old, "")
    unpack = "".join(cells[3]["source"])
    old_ex = 'os.environ["MLFLOW_EXPERIMENT_NAME"] = "plan-edit"'
    assert old_ex in unpack
    unpack = unpack.replace(old_ex, 'os.environ["MLFLOW_EXPERIMENT_NAME"] = "plan-edit-run2"')
    return [settings, "".join(cells[2]["source"]), unpack]


def cell(kind: str, text: str, i: int) -> dict:
    c: dict = {"id": f"run2-{i:02d}", "cell_type": kind, "metadata": {}, "source": text.splitlines(keepends=True)}
    if kind == "code":
        c.update(execution_count=None, outputs=[])
    return c


def build() -> dict:
    with open(SRC, encoding="utf-8") as fh:
        src = json.load(fh)
    settings, install, unpack = setup_cells(src)
    parts = [("markdown", INTRO), ("code", JOIN), ("code", settings), ("code", install), ("code", unpack), ("code", STAGES),
             ("markdown", "## Smoke run\n\nEvery stage on a tiny subset with the real models (about 15 minutes)."),
             ("code", SMOKE),
             ("markdown", "Run 1's model, rebuilt and scored again (agent eval with the edit kinds in the tool "
                          "lines)."),
             ("code", 'timed(F, "start", start)'),
             ("markdown", "Casual paraphrases, oracle agent episodes, replay sample, GRPO pool."),
             ("code", 'timed(F, "data", data)'),
             ("markdown", "SFT on agent turns + casual + replay, from run 1's model (LoRA, 1 epoch)."),
             ("code", 'timed(F, "sft2", sft2)'),
             ("markdown", "GRPO on the rows the SFT-2 model still gets wrong."),
             ("code", 'timed(F, "grpo2", grpo2)'),
             ("markdown", "Agent evals of the new models (the same 60 held-out episodes as run 1)."),
             ("code", 'timed(F, "agents", agents)'),
             ("markdown", "## Results"),
             ("code", RESULTS)]
    return {"cells": [cell(k, t, i) for i, (k, t) in enumerate(parts)], "metadata": src["metadata"],
            "nbformat": src["nbformat"], "nbformat_minor": src["nbformat_minor"]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args(argv)
    text = json.dumps(build(), indent=1, ensure_ascii=False) + "\n"
    if args.check:
        with open(OUT, encoding="utf-8") as fh:
            if fh.read() != text:
                print("lab_run2.ipynb is out of date: run make_run2_notebook.py", file=sys.stderr)
                return 1
        print("lab_run2.ipynb is up to date")
        return 0
    with open(OUT, "w", encoding="utf-8") as fh:
        fh.write(text)
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
