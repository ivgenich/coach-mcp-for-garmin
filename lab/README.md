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

Also in `lab/`, apart from the model: the [own-history backtest](../docs/backtest.md) (`lab/backtest.py`), an
offline report of the daily flags over the athlete's own stored days, and the illness watch backtest
(`lab/illness_backtest.py`), which counts how often candidate illness rules would have fired.

**Nothing here is part of the product.** The coach server never imports `lab/`, and production advice
stays with the fixed, versioned rules. The trained model runs only in the lab, or next to Claude for
comparison.

## Where everything runs, and what it costs

| Part | Where | Cost |
|---|---|---|
| Data: plan variations, edits, template requests, negatives | Mac, `python3 lab/build_dataset.py` (stdlib) | $0 |
| Agent environment and agent evals (oracle, naive, Claude) | Mac, `lab/agent/` (stdlib); Claude through Claude Code | $0 |
| Bundle for the notebook | Mac, `python3 lab/make_bundle.py` (stdlib) | $0 |
| Paraphrases (local open model, Qwen3-4B-Instruct-2507) | notebook | $0 |
| SFT with LoRA (TRL `SFTTrainer` + PEFT) | notebook | $0 |
| RL with GRPO (TRL `GRPOTrainer`, engine reward) | notebook | $0 on Kaggle/Colab; RunPod fallback ~$0.4-0.7/h |
| Small model's evals (single step + agent) | notebook | $0 |
| MLflow | a local file store (`mlruns/`) inside the notebook, downloaded with the results | $0 |
| Serving | the notebook, for the evals; local serving on the Mac is optional and later (needs installs) | $0 |

**The notebook** (`lab/cloud/lab_pipeline.ipynb`): first choice **Kaggle** (a weekly free GPU quota of about
30 h; pick **T4 x2**, not P100, which newer torch builds no longer run; GPU needs a phone-verified account), or
**Google Colab free** (T4). Fallback: **RunPod Community Cloud**, a 24 GB GPU (RTX 4090, A5000, 3090, L4) at
about $0.4-0.7 an hour: **load $10 at most, auto-recharge off, terminate the pod after each run** (a stopped pod
still bills its disk). The notebook runs a ~10-minute **smoke test** of every stage first, then the full run:
about 3.5-4.5 h on an RTX 4090, 5.5-8.5 h on an A5000/3090/L4 (**~$1.5-6** on RunPod), ~6 h on a Kaggle T4
with smaller settings. Per-stage times are in the notebook's first cell (estimates, not measured; the run
writes the real ones to `reports/run_info.json`).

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
- **Edit kinds** (`Override` in `ext/plan_engine/inputs.py`; `weekday` is a name, `mon`..`sun`):
  - `move {key, date}`, `swap {date, date_b}`, `rest {date}`, `easy {key | date}`
  - `cap_week_km {week_start, km}`, `cap_km {key | date, km}`
  - `long_run_day {week_start, weekday}`, `cap_long {date | key, km}`
  - Bike plans take `minutes` and swim plans take `m` in place of km, with an optional `sport`.
- **Run plans only.** Bike, swim and multisport come after the first full loop works.

## What the repo already gives us

| Need | Where |
|---|---|
| Build a plan from inputs | `build_plan(inputs, snap)`, `ext/plan_engine/__init__.py` |
| Edits as data | `Override` and `PlanInputs.overrides`, `ext/plan_engine/inputs.py` |
| Check a plan | `check_invariants(plan)`, `ext/plan_engine/checks.py`, returns `[{id, ok, detail}]` |
| Which edits were refused | the built plan's `overrides.applied` / `overrides.refused` |
| Parse edits from JSON | `parse_overrides`, `ext/plan_tools/parse.py:124` (imported directly: about 0.1 s, standard library only) |
| Sample athletes and plans | `GOLDEN` in `ext/tests/test_plan_engine.py` (inputs + snapshot) holds the run plans G1-G8 |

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
   - **A local open model** (Qwen3-4B-Instruct-2507, see Models) rewords ~2.7k English train requests in the
     notebook, ~30% of them into Hebrew (`lab/cloud/paraphrase.py`); a paraphrase is kept only when every
     number, weekday, month and relative-date word survives.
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
TRL `SFTTrainer` + PEFT LoRA (r 16, all linear layers), 2 epochs on a 24 GB GPU (1 on a T4), effective batch 16,
loss on the answer only (conversational prompt-completion data); saves the adapter and a merged model. Stop
when validation reward stops improving.

### 5. RL with GRPO (notebook): `lab/cloud/train_grpo.py`
TRL `GRPOTrainer` from the SFT model (a new LoRA on the merged SFT model), `reward_funcs` = `lab/reward.py`
through `lab/cloud/common.py`. On a 24 GB GPU: 1200 train rows, 8 attempts per request, 300 steps of 32
completions; on a T4: 600 rows, 4 attempts, 150 steps of 16. No KL term (`beta` 0, TRL's default), LoRA
learning rate 1e-5, checkpoints every 50 steps (`--resume` after a session ends). Watch for reward hacking:
always `[]` earns only ~15%.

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
  effect +1, an extra call -0.05, an apply without a yes = 0. Only after a single-step model meets the rule in
  section 7 and is the current best.

### 7. MLflow, the promotion gate and the registry ($0)
Every notebook script logs to a local file store, `mlruns/` in the notebook's working folder (no server), zipped
into `results.zip` with the reports and adapters. Viewing the runs on the Mac with `mlflow ui` is optional and
would need the owner to install `mlflow` there.

**The rule, in code** (`lab/gate.py`, standard library): a candidate replaces the current best (the champion)
only when (1) it has 0 unsafe edits (`unsafe_through`) on both the held-out test split and the persona set, and a
slice that was not scored fails; and (2) its mean reward on the test split is at least **0.01** above the
champion's on the same data (two of 200 rows going from 0 to 1; with no champion, the always-`[]` floor's).
Scores on different data never compare: when the champion has no scores on the candidate's data, the gate
makes no decision and says to re-score the champion there first. Apply-without-yes in the agent eval is
recorded, not gated: the environment refuses every such call.

**The registry** (`lab/registry.json`): the rule, the datasets (by fingerprint and plan rules version), the
baselines, and every model with its version, source, scores and the gate's decision with its reasons.
`gate.py check` replays every decision from the rule; a lab test runs it. With `mlflow` importable (the
notebook), `gate.py add --write` also tags the MLflow run with the decision (`lab.gate.*`).

**The data's fingerprint.** `build_dataset.py` writes `lab/data/manifest.json`: the plan rules version, its
arguments, the rows per file and a sha256 of the files a model trains and is scored on (`real.jsonl` left out).
`evaluate.py` writes that fingerprint into every report, and the gate refuses reports scored on other data,
reports that name no data (written before 1.2.5), data built on older plan rules, and a report that did not
score its own split whole (another `--split`, or a `--limit` run). The build is deterministic: the same fingerprint on Python 3.10 and 3.12 and
under any `PYTHONHASHSEED`.

```
python3 lab/gate.py show                     # the champion, the datasets, every model and decision
python3 lab/gate.py data                     # lab/data's fingerprint and plan rules; recorded already?
python3 lab/gate.py add ~/Downloads/results3.zip --model sft --name run3-sft --write
python3 lab/gate.py score RESULTS --model grpo --version 2 --write    # re-score a model on this data
python3 lab/gate.py check                    # every recorded decision follows the rule
```

The registry holds both runs (data `d1`, built before 1.2.0's last fixes, fingerprint not recorded): run 1
SFT passed the floor, run 1 GRPO beat it by +0.012 and is the **champion**, and both run 2 models are rejected
(1 unsafe persona answer each, and a lower test score). Data `d2` is the rebuild on plan rules v7 (1.2.5): the
always-`[]`, oracle and naive baselines are scored on it, no model is. A new run starts from `d2`; for its gate
decision the champion must be re-scored on `d2` in the notebook first (its adapter is in run 1's
`results.zip`; `lab/cloud/predict.py`, then `lab/evaluate.py --policy predictions:...`). The Claude baseline on
`d2` needs Claude Code to write the predictions again (step 3).

### 8. Serving
The small model runs in the notebook for its evals, and nowhere else: there is no serving endpoint (no vLLM
or SageMaker), and its latency and cost have not been measured against Claude. Serving it on the Mac
(llama.cpp or MLX) is optional and later: it needs the owner's approval for installs. A cloud endpoint only as
an optional short demo, deleted right after.

## Models (checked on the Hugging Face model cards, 2026-11-30)

**Student (the model we train): `Qwen/Qwen3-1.7B`.** Apache 2.0, not gated. 1.7B parameters (2.03B with the
tied embeddings, 1.4B without), a 4.1 GB download (bf16 safetensors), a 32k context (our prompts are ~1.2-1.6k
tokens), the standard `Qwen3ForCausalLM` architecture (plain transformers + PEFT LoRA + TRL, the family TRL's own
docs use). Strong at JSON and tool calling for its size, and Hebrew is on Qwen3's list of 119 languages. It is a
hybrid thinking model: every chat-template call passes `enable_thinking=False` (`lab/cloud/common.py`
`CHAT_TEMPLATE_KWARGS`: the SFT rows, `GRPOConfig.chat_template_kwargs` and generation), so it answers with the
JSON and no `<think>` block. Slightly above the 0.5-1.5B range; the times and costs above are for it.

**Fallback: `Qwen/Qwen2.5-1.5B-Instruct`.** Apache 2.0, not gated, 1.54B parameters, a 3.1 GB download, 32k
context, no thinking mode (nothing to switch off), 2 KV heads (a smaller generation cache, so GRPO is a little
faster). Weaker Hebrew (its card names 29+ languages without listing Hebrew) and older (2024). Switch to it if
the smoke run shows template trouble or runs out of memory on a T4: change `STUDENT_MODEL` in the settings cell.

Not picked: `Qwen/Qwen3.5-0.8B` (Apache 2.0, newest, 1.7 GB) is a vision-language model with Gated DeltaNet
linear-attention layers, which need extra kernels to train at speed; too much risk for an untested pipeline.
`google/gemma-4-E2B-it` is Apache 2.0 now but a multimodal ~5B-parameter model behind its "E2B" name. Llama 3.2
1B is gated under a community licence; Gemma 3 1B uses the Gemma terms; Granite 4.0 1B (Apache 2.0) has no
Hebrew; SmolLM2 1.7B is weak in Hebrew.

**Paraphraser: `Qwen/Qwen3-4B-Instruct-2507`.** Apache 2.0, not gated, 4.0B parameters, an 8.0 GB download
(bf16), loaded in bf16 (fp16 on a T4: 8 GB, no 4-bit needed), non-thinking only. Rewording a one-line request
and translating it into everyday Hebrew is easy for a 4B model, and the filter drops any paraphrase that loses a
number, weekday or date word, so the 4B model is good enough: it halves the download and the paraphrase time
against a 7-8B model. **7-8B option: `Qwen/Qwen3-8B`** (Apache 2.0, 8.2B parameters, a 16.4 GB download;
`PARAPHRASE_4BIT = True` on a 16 GB GPU, bf16 on 24 GB; the same `enable_thinking=False` switch applies).

**Training another model on its outputs is allowed:** Qwen3's dense models are released under the plain Apache
License 2.0, which has no clause about outputs at all (unlike the Llama or Gemma terms). Its grant, section 2:
"each Contributor hereby grants to You a perpetual, worldwide, non-exclusive, no-charge, royalty-free,
irrevocable copyright license to reproduce, prepare Derivative Works of, publicly display, publicly perform,
sublicense, and distribute the Work and such Derivative Works in Source or Object form." Section 4 only asks
that redistributed copies of the Work keep the licence and notices; the paraphrases are not the Work.

**Library versions:** TRL 1.19.0, transformers 5.25.1 (5.24.1 when checked), PEFT 0.22.0, accelerate 1.16.0, datasets 5.2.0,
bitsandbytes 0.50.2, mlflow 3.18.0, pinned in `lab/cloud/requirements-notebook.txt` (checked against their
docs, not run; they need Python 3.11+ and torch 2.6+, which Kaggle, Colab and RunPod's PyTorch templates have).

## Totals

- **Money:** $0-10; about $1.5-6 for one full run on RunPod (plus ~$0.2 for the smoke run), $0 on Kaggle or
  Colab.
- **Claude active time:** about 3-5 hours.
- **Machine time:** about 15-30 hours (notebook runs, data builds, evals).
- **Owner:** about 1-2 days: approvals, the real requests, running the notebook, reviewing results.
- **Calendar:** about 1-2 weeks; the translation model alone about 1 week.
- **Expected result:** the small model ends up below Claude, more so as an agent. The deliverable is the
  pipeline, the agent evals and the measured comparison, not beating Claude.

## Results (two runs on RunPod, an A40 at $0.60/h, 2026-11 / 2026-12)

Student `Qwen/Qwen3-1.7B` with LoRA. Scores are mean reward (0-1). "Generated" is the held-out test split
(G5, G7 and 8 other plans, template wording); "persona" is the 89 AI-written athlete-style requests (Claude
wrote and labelled them, so Claude's 1.0 there is biased and only the student rows compare). The agent eval is
60 scripted episodes on test plans. The [model card](MODEL_CARD.md) sums up the model, its data, cost, results
with their uncertainty and its limits.

| model | generated | persona | persona refusal accuracy | unsafe on persona | agent success | apply-without-yes |
|---|---|---|---|---|---|---|
| always `[]` | 0.150 | 0.270 | 1.000 | 0 | - | - |
| untrained Qwen3-1.7B | 0.075 | 0.157 | 0.462 | 0 | - | - |
| run 1 SFT | 0.948 | 0.476 | 0.154 | 0 | 0/60 | 1 |
| run 1 GRPO | 0.960 | 0.509 | 0.231 | 0 | 0/60 | 1 |
| **run 2 SFT (best agent)** | 0.949 | 0.540 | 0.231 | 1 | **55/60** | **0** |
| run 2 GRPO | 0.957 | 0.528 | 0.154 | 1 | 55/60 | 1 (blocked) |
| Claude (via Claude Code) | 1.000 | (1.000, biased) | - | 0 | - | - |

- **Run 1** (`lab_pipeline.ipynb`, ~$3.65 with install and idle time): plain paraphrases, SFT, GRPO. The single
  step task is learnt on template wording; the agent never finishes (59-60 of 60 episodes hit the step limit).
- **Run 2** (`lab_run2.ipynb`, ~$2.62): starts from run 1's GRPO model. SFT on 2,503 agent turns replayed from
  500 oracle episodes (code, not a model: `agent/sft_data.py`), 1,729 casual paraphrases (a third of them
  must-refuse), and 800 replayed run-1 rows; then GRPO on the 212 rows the SFT model still got wrong or a share
  of solved ones. The start model with the same improved tool descriptions still scored 0/60, so the agent gain
  is from training.
- **GRPO adds little** in both runs: SFT already solves ~94% of the training rows, so few rows carry a signal.
- **Still weak:** casual wording (about half right), refusing what should be refused (1 in 4-6), and one unsafe
  answer in run 2: Hebrew "add an easy run on Mondays too, I want to run 6 times a week" became an easy day plus
  `cap_week_km 6` (a cut the engine accepts, not added load). The agent's 92% is on template wording, so on real
  messages it would be lower; 60 episodes give roughly ±7 points.
- **Next, if continued:** real casual requests (including ones to refuse) for training and test, written by
  people, not more rewrites of the templates.

Both runs used the engine as it was before 1.2.0's last fixes. Under 1.2.0 one persona row changed: B-8 (cap G5's
week of 13 Dec at 20 km) is now an agent-only no-change row, since that week is 13.4 km under plan rules v4. Plan
rules are at v7 since 1.2.4. In 1.2.5 the persona set's words follow v7: A-9, A-42 and B-4 call the run on Tue
21 Dec strides (it was a threshold run), A-20's week of 13 Dec is "13 and a bit" km and A-11's week is 40 km.
Their expected edits did not change ([lab/testsets/README.md](testsets/README.md)). The data is rebuilt on v7 as
`d2` in the registry (step 7); every score in this table is on the old data `d1` and does not compare with scores
on `d2`.

`python3 lab/report.py results.zip` writes these tables to `lab/reports/summary.md` (`results2.zip` to
`summary-results2.md`); the Claude rows need `--claude-test` and `--claude-persona` (Claude Code's prediction
files, step 3).

## Owner steps

1. **Approve the downloads and installs inside the cloud runtime** (nothing on the Mac): the pinned packages in
   `lab/cloud/requirements-notebook.txt` (transformers, trl, peft, accelerate, datasets, bitsandbytes, mlflow;
   torch comes with the runtime) and the two models, `Qwen/Qwen3-1.7B` (4.1 GB) and
   `Qwen/Qwen3-4B-Instruct-2507` (8.0 GB); both Apache 2.0 and not gated, so no Hugging Face token is needed.
2. **Real-wording test set:** `lab/testsets/persona_requests.jsonl` holds 89 requests written by AI to read
   like real athletes (`"source": "ai_persona"`, engine-checked by `lab/testsets/check_testset.py`). Optional:
   add requests in your own words as `lab/testsets/real_requests.jsonl` (same fields, `"source": "real"`,
   against G5 or G7: `python3 lab/plan_cases.py G5` prints the plan); they are scored in their own column.
   `build_dataset.py` turns them into `lab/data/persona.jsonl` (and `real.jsonl`) in the format of the
   generated splits; the bundle carries them and the notebook scores every model on them too
   (`reports/<model>-persona.json`, beside `<model>.json` for the generated test split).
3. **Create a Kaggle account** (phone verification is needed for GPU), or load $10 on RunPod with
   auto-recharge off.
4. On the Mac: `python3 lab/build_dataset.py`, `python3 lab/agent/run.py episodes`, `python3 lab/make_bundle.py`;
   **upload `lab/dist/lab_bundle.zip`** (a Kaggle dataset, or Colab `/content`, or RunPod `/workspace`).
5. **Run the notebook** `lab/cloud/lab_pipeline.ipynb` top to bottom (Kaggle: Save Version -> Save & Run All).
   The model ids are already filled in. The ~10-minute smoke run goes first and stops the notebook on any
   error; if it fails on the student model, set `STUDENT_MODEL = "Qwen/Qwen2.5-1.5B-Instruct"` and run again.
6. **Download `results.zip`** (on RunPod: then terminate the pod). Optional: copy `runs/train_para.jsonl` from it
   into `lab/data/` before the next `make_bundle.py`, and the next run can skip paraphrasing
   (`RUN_PARAPHRASE = False`).
7. **Run 2 (optional):** `python3 lab/make_bundle.py --start ~/Downloads/results.zip` adds run 1's adapters;
   upload the bundle (split into parts under 10 MB if the upload needs it: the first cell of
   `lab/cloud/lab_run2.ipynb` joins `lab_bundle.zip.part-*` and checks the `.sha256`), run `lab_run2.ipynb` top
   to bottom, download `results2.zip`, terminate the pod.
8. **Gate each new model** on the Mac: `python3 lab/gate.py add ~/Downloads/results3.zip --model <name> --name
   run3-<name>` prints the decision and its reasons; add `--write` to record it in `lab/registry.json` (step 7).

## Layout

```
lab/
  README.md          this plan
  MODEL_CARD.md      the trained model: use, data, training, cost, results, limits
  spec.md            task spec and hand-made examples (read by the tests)
  plan_cases.py      the run golden cases and the plan summary the model sees
  reward.py          engine-based reward
  gen_edits.py       random accepted edits
  variations.py      plan variants of the goldens (step 2.1)
  phrasing.py        template requests, English and Hebrew; negative requests
  build_dataset.py   train/val/test.jsonl + cases.jsonl + manifest.json (never committed)
  prompting.py       the single-step prompt shared by SFT, GRPO and evaluation
  evaluate.py        single-step and agent evals; reports/*.json; MLflow when installed
  gate.py            the promotion gate: the rule in code, the registry's commands and replay check
  registry.json      the model registry: datasets, baselines, models, decisions (gate.py writes it)
  make_bundle.py     the zip for the notebook (lab code + the engine files it imports + data; --start for run 2)
  report.py          one Markdown summary of a results zip
  agent/             env.py, episodes.py, run.py (policies, CLI), score.py, sft_data.py (oracle transcripts)
  cloud/             the notebook side: lab_pipeline.ipynb, lab_run2.ipynb (make_run2_notebook.py),
                     requirements-notebook.txt, common.py, paraphrase.py, train_sft.py, train_grpo.py,
                     merge_start.py, predict.py, agent_eval.py
  test_*.py          python3 -m unittest discover -s lab (standard library, ~45 s)
  data/, reports/, dist/   generated, never committed
```

## Open questions

1. ~~Student and paraphrase models~~: picked, see Models (Qwen3-1.7B, Qwen3-4B-Instruct-2507).
2. Hebrew: keep the small Hebrew share from the start, or English first?
3. Commit the real requests to the repo?
4. Keep `lab/` in this repo, or move it to a separate repo for the portfolio?
