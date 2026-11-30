# Lab: a trained plan-edit agent

A learning and portfolio project: a small open model learns to turn an athlete's request in words into the
plan engine's edit operations, and the same model then works as an agent that looks at the plan, proposes
edits, fixes them when the server refuses, asks for a yes and only then saves. The plan engine is the reward
for both. MLflow tracks the runs.

**The cheap version.** Budget $10-20 at most, ideally $0. **Nothing is installed on the owner's Mac** (Apple
M1 Pro, 16 GB, Python 3.10): the Mac builds the data and runs the agent evals with plain Python (standard
library only). Everything that needs a model (paraphrases, SFT, GRPO, the small model's evals) runs in **one
cloud notebook** on a free GPU.

```
the agent:  plan_get -> [translate request -> edits] -> plan_preview -> refused? fix and retry
            -> ask "apply?" -> only after yes: plan_apply_changes
                     ^
                     the single-step skill (steps 1-6 below) is this box
```

**Nothing here is part of the product.** The coach server never imports `lab/`, and production advice
stays with the fixed, versioned rules. The trained model runs only in the lab, or next to Claude for
comparison.

## Where everything runs, and what it costs

| Part | Where | Cost |
|---|---|---|
| Data: plan variations, edits, template requests, negatives | Mac, `python3 lab/build_dataset.py` (stdlib) | $0 |
| Agent environment and agent evals (oracle, naive, Claude) | Mac, `lab/agent/` (stdlib); Claude through Claude Code | $0 |
| Bundle for the notebook | Mac, `python3 lab/make_bundle.py` (stdlib) | $0 |
| Paraphrases (local open 7-8B model, 4-bit) | notebook | $0 |
| SFT with LoRA (TRL `SFTTrainer` + PEFT) | notebook | $0 |
| RL with GRPO (TRL `GRPOTrainer`, engine reward) | notebook | $0 on Kaggle/Colab; RunPod fallback ~$0.3-0.7/h |
| Small model's evals (single step + agent) | notebook | $0 |
| MLflow | a local file store (`mlruns/`) inside the notebook, downloaded with the results | $0 |
| Serving | the notebook, for the evals; local serving on the Mac is optional and later (needs installs) | $0 |

**The notebook** (`lab/cloud/lab_pipeline.ipynb`): first choice **Kaggle** (a weekly free GPU quota; T4 x2 or
P100; GPU needs a phone-verified account), or **Google Colab free** (T4). Fallback: **RunPod Community Cloud**, a
24 GB GPU at about $0.3-0.7 an hour (check the console): **load $10 at most, auto-recharge off, terminate the pod
after each run** (a stopped pod still bills its disk). Runs stay short: a 0.5-1.5B model, LoRA, 4 attempts per
request, ~150 GRPO steps, a checkpoint every 50 steps.

## The task

```
[plan summary]  +  "I'm travelling Tuesday, and keep the week under 50 km"
        |
        v   the model
[{"kind": "rest",        "date": "2026-12-08"},
 {"kind": "cap_week_km", "week_start": "2026-12-07", "km": 50}]
        |
        v   the plan engine
accepted (invariants hold), or refused with the rule it breaks
```

- **Input:** the request, plus a compact summary of the plan: weeks, dates, session keys, roles and km.
- **Output:** a JSON list of edits in the format `plan_preview` takes, or `[]` when the request cannot be
  done safely (for example it would add load).
- **Edit kinds** (`ext/plan_engine.py:289`, `Override`; `weekday` is a name, `mon`..`sun`):
  - `move {key, date}`, `swap {date, date_b}`, `rest {date}`, `easy {key | date}`
  - `cap_week_km {week_start, km}`, `cap_km {key | date, km}`
  - `long_run_day {week_start, weekday}`, `cap_long {date | key, km}`
  - Bike plans take `minutes` and swim plans take `m` in place of km, with an optional `sport`.
- **Run plans only.** Bike, swim and multisport come after the first full loop works.

## What the repo already gives us

| Need | Where |
|---|---|
| Build a plan from inputs | `build_plan(inputs, snap)`, `ext/plan_engine.py:4879` |
| Edits as data | `Override` (`:289`), `PlanInputs.overrides` (`:333`) |
| Check a plan | `check_invariants(plan)` (`:4415`) returns `[{id, ok, detail}]` |
| Which edits were refused | the built plan's `overrides.applied` / `overrides.refused` |
| Parse edits from JSON | `parse_overrides`, `ext/plan_tools.py:303` (imported directly: about 0.1 s, standard library only) |
| Sample athletes and plans | `GOLDEN` in `ext/test_plan_engine.py` (inputs + snapshot) holds the run plans G1-G8 |

No Garmin, MCP or database is needed. Everything runs offline in Python.

## Steps

### 0. Task spec - built
`lab/spec.md`: the plan summary the model sees, the output format, 10 hand-made examples (3 must be refused).

### 1. Reward - built: `lab/reward.py`
0.0 not a JSON list of valid edits; 0.2 parses but the engine refuses an edit or an invariant fails; 0.5
accepted but another plan; 1.0 the same effect as the expected edits (`same_effect` compares the resulting
plans, not the edit lists). `[]` scores 1.0 only when the request must be refused; `[]` to a doable request
scores 0.0, so always answering `[]` scores only the share of negatives. See `lab/spec.md` "Scoring".

### 2. Data - built (Mac, $0): `lab/build_dataset.py`
The answer first, then the words, so every label is right by construction.

1. **Plans** (`lab/variations.py`): variants of G1-G8: the calendar moved by whole weeks, the race date
   (+-6 weeks), the distance (5k, 10k, half, marathon, custom), the goal time (Riegel-scaled, or none), rest
   days and run days (some patterns leave a free day for moves), the long-run day, quality sessions, weekly km
   (x0.7-1.4) and B races (kept, dropped or added). A variant is kept only when `build_plan` accepts it, every
   invariant holds and the plan has 4-18 weeks (about 70% of tries are kept; most others are too long).
2. **Edits** (`lab/gen_edits.py`): 1-3 random edits per plan; the engine keeps only accepted ones that change
   the plan.
3. **Words**, three sources:
   - **Templates** (`lab/phrasing.py`): 1-3 requests per edit list, absolute dates ("Wed 8 Dec") and relative
     ones when unambiguous ("tomorrow", "Thursday", "next Tuesday", "the 8th", "next week", "W5"); a small
     Hebrew bank (lang `he`, ~10%).
   - **A local open 7-8B model** rewords train requests in the notebook (`lab/cloud/paraphrase.py`); a
     paraphrase is kept only when every number, weekday, month and relative-date word survives.
   - **Your own:** 50-100 real requests (see Owner steps).
4. **Negatives** (~15%): longer long run, longer easy run, higher week, a move onto a rest day or into another
   week, an extra or harder session, dropping a race; expected `[]`. Each one's implied edit is checked: the
   engine refuses it, or no edit kind can do it at all.

| Set | Size | Plans | Rule |
|---|---|---|---|
| train | 3000 | ~93 variants | |
| val | 300 | 12 variants | |
| test | 200 synthetic + 50-100 real | ~43 variants: **every variant of G5 and G7** plus 8 others | no test plan is ever in train or val |

G5 and G7 are reserved for test as whole families: a hand-written test set on those goldens lives in
`lab/testsets/` (written separately). **Claude's output is not used as training data** (Anthropic's terms
restrict it); Claude appears only as a baseline.

### 3. Baselines
- Always `[]` (the reward-hacking floor) and the untrained student model: in the notebook.
- **Claude**, through Claude Code on the Mac ($0): for single step, Claude Code writes
  `{"id", "completion"}` lines for `test.jsonl` and `lab/evaluate.py --policy predictions:FILE` scores them;
  for the agent, `lab/agent/run.py start/act` lets Claude Code play each episode with the same tools.

### 4. SFT with LoRA (notebook): `lab/cloud/train_sft.py`
TRL `SFTTrainer` + PEFT LoRA (r 16, all linear layers), 1-3 epochs, loss on the answer only; saves the adapter
and a merged model. Stop when validation reward stops improving.

### 5. RL with GRPO (notebook): `lab/cloud/train_grpo.py`
TRL `GRPOTrainer` from the SFT model, `reward_funcs` = `lab/reward.py` through `lab/cloud/common.py`. Short:
800 train rows, 4 generations per prompt, ~150 steps, checkpoints every 50 (`--resume` after a session ends).
Watch for reward hacking: always `[]` earns only ~15%.

### 6. Evaluation: `lab/evaluate.py` (Mac or notebook)
Mean reward, exact effect, engine-accepted rate, parse failures, refusal accuracy and false refusals,
**unsafe edits that get past the engine on a must-refuse row (must be 0)**, reward by language, latency.
Real-wording score: the same report on the owner's real requests, once each has a hand-checked label
(Claude Code proposes the edits, the owner confirms, the engine checks them).

### 6b. The agent - environment and evals built (Mac, $0): `lab/agent/`
- **Environment** (`env.py`): `plan_get`, `plan_preview` (applied/refused from `build_plan`), `ask_user` (a
  scripted athlete: yes, no, or a correction), `plan_apply_changes` (refused unless the athlete's last answer
  after the last preview was yes, for exactly those edits). JSON tool schemas; a 12-action limit.
- **Episodes** (`episodes.py`): straight; refused first (the natural move is refused, the swap or long-run day
  fixes it); athlete says no; athlete corrects the km; must refuse.
- **Policies** (`run.py`): `policy(messages, tools) -> action`. An oracle (must score 100%, 0 violations), a
  naive one that applies without asking (must be caught), `TextPolicy(generate)` for any text model (the
  notebook plugs in the small model), and Claude through Claude Code.
- **Metrics** (`score.py`): right final plan, fixed after a refusal, apply-without-yes violations (must be 0),
  tool calls, turns.
- **Agent RL: optional, later** (about $5-10 more on RunPod, or free GPU time): GRPO on whole episodes, right
  effect +1, an extra call -0.05, an apply without a yes = 0. Only after the single-step model passes its gate.

### 7. MLflow (notebook, $0)
Every script logs to a local file store, `mlruns/` in the notebook's working folder (no server), zipped into
`results.zip` with the reports and adapters. The release gate is read from the reports: a candidate beats the
current best on the test set with 0 unsafe edits. Viewing the runs on the Mac with `mlflow ui` is optional and
would need the owner to install `mlflow` there.

### 8. Serving
The small model runs in the notebook for its evals. Serving it on the Mac (llama.cpp or MLX) is optional and
later: it needs the owner's approval for installs. A cloud endpoint only as an optional short demo, deleted
right after.

## Models (the owner picks; names not checked)

These could not be checked against current releases (no network in the session that wrote this): pick the
newest model that meets the criteria when starting.

- **Student, 0.5-1.5B instruct:** a licence that allows fine-tuning and sharing adapters (Apache 2.0 or MIT
  preferred); a chat template; good at instruction following and JSON; a 4k+ context (prompts are ~1.2k
  tokens); Hebrew support if Hebrew stays in scope. Example families: Qwen2.5 / Qwen3 small instruct models,
  Llama 3.2 1B Instruct (community licence), Gemma 3 1B (Gemma terms), SmolLM2 1.7B (weak in Hebrew). Download
  in the notebook: about 1-3.5 GB.
- **Paraphraser, 7-8B instruct** (loaded in 4-bit, ~5 GB of GPU memory): a licence that allows training other
  models on its outputs; good English and Hebrew. Example families: Qwen2.5 7B Instruct (Apache 2.0), Llama 3.1
  8B Instruct (check its terms on outputs), Mistral 7B Instruct (weak in Hebrew). Download in the notebook:
  about 15 GB.

## Totals

- **Money:** $0-20; expected about $5-10 if RunPod is used, $0 on Kaggle or Colab.
- **Claude active time:** about 3-5 hours.
- **Machine time:** about 15-30 hours (notebook runs, data builds, evals).
- **Owner:** about 1-2 days: approvals, the real requests, running the notebook, reviewing results.
- **Calendar:** about 1-2 weeks; the translation model alone about 1 week.
- **Expected result:** the small model ends up below Claude, more so as an agent. The deliverable is the
  pipeline, the agent evals and the measured comparison, not beating Claude.

## Owner steps

1. **Approve the downloads and installs inside the cloud runtime** (nothing on the Mac): the packages in
   `lab/cloud/requirements-notebook.txt` (transformers, trl, peft, accelerate, datasets, bitsandbytes, mlflow;
   torch comes with Kaggle and Colab) and the two models (see Models).
2. **Real-wording test set:** `lab/testsets/persona_requests.jsonl` holds 89 requests written by AI to read
   like real athletes (`"source": "ai_persona"`, engine-checked by `lab/testsets/check_testset.py`). Optional:
   add requests in your own words as `lab/testsets/real_requests.jsonl` (same fields, `"source": "real"`,
   against G5 or G7: `python3 lab/plan_cases.py G5` prints the plan); they are scored in their own column.
3. **Create a Kaggle account** (phone verification is needed for GPU), or load $10 on RunPod with
   auto-recharge off.
4. On the Mac: `python3 lab/build_dataset.py`, `python3 lab/agent/run.py episodes`, `python3 lab/make_bundle.py`;
   **upload `lab/dist/lab_bundle.zip`** (a Kaggle dataset, or Colab / RunPod upload).
5. **Run the notebook** `lab/cloud/lab_pipeline.ipynb` (fill in the two model ids first).
6. **Download `results.zip`** (on RunPod: then terminate the pod).

## Layout

```
lab/
  README.md          this plan
  spec.md            task spec and hand-made examples (read by the tests)
  plan_cases.py      the run golden cases and the plan summary the model sees
  reward.py          engine-based reward
  gen_edits.py       random accepted edits
  variations.py      plan variants of the goldens (step 2.1)
  phrasing.py        template requests, English and Hebrew; negative requests
  build_dataset.py   train/val/test.jsonl + cases.jsonl (never committed)
  prompting.py       the single-step prompt shared by SFT, GRPO and evaluation
  evaluate.py        single-step and agent evals; reports/*.json; MLflow when installed
  make_bundle.py     the zip for the notebook (lab code + the engine files it imports + data)
  agent/             env.py, episodes.py, run.py (policies, CLI), score.py
  cloud/             the notebook side: lab_pipeline.ipynb, requirements-notebook.txt, common.py,
                     paraphrase.py, train_sft.py, train_grpo.py, predict.py, agent_eval.py
  test_*.py          python3 -m unittest discover -s lab (standard library, ~25 s)
  data/, reports/, dist/   generated, never committed
```

## Open questions

1. Student and paraphrase models: which current ones (check the licences)?
2. Hebrew: keep the small Hebrew share from the start, or English first?
3. Commit the real requests to the repo?
4. Keep `lab/` in this repo, or move it to a separate repo for the portfolio?
