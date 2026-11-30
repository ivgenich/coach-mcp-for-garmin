# Lab: a trained plan-edit agent

A learning and portfolio project, built in one go: a small open model learns to turn an athlete's
request in words into the plan engine's edit operations, and the same model then works as an agent
that looks at the plan, proposes edits, fixes them when the server refuses, asks for a yes and only
then saves. The plan engine is the reward for both. MLflow tracks the runs, holds the registry and
gates every release.

**One build, two skills.** All code (data, reward, translation training, agent loop, agent evals,
MLflow) is written together. Training runs in order, because the agent needs the translation skill
first:

```
the agent:  plan_get -> [translate request -> edits] -> plan_preview -> refused? fix and retry
            -> ask "apply?" -> only after yes: plan_apply_changes
                     ^
                     the single-step skill (steps 1-6 below) is this box
```

**Nothing here is part of the product.** The coach server never imports `lab/`, and production advice
stays with the fixed, versioned rules. The trained model runs only in the lab, or next to Claude for
comparison.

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
- **Edit kinds** (`ext/plan_engine.py:289`, `Override`):
  - `move {key, date}`, `swap {date, date_b}`, `rest {date}`, `easy {key | date}`
  - `cap_week_km {week_start, km}`, `cap_km {key | date, km}`
  - `long_run_day {week_start, weekday}`, `cap_long {date | key, km}`
  - Bike plans take `minutes` and swim plans take `m` in place of km, with an optional `sport`.
- **Start with run plans only.** Add bike, swim and multisport after the first full loop works.

## What the repo already gives us

| Need | Where |
|---|---|
| Build a plan from inputs | `build_plan(inputs, snap)`, `ext/plan_engine.py:4879` |
| Edits as data | `Override` (`:289`), `PlanInputs.overrides` (`:333`) |
| Check a plan | `check_invariants(plan)` (`:4415`) returns `[{id, ok, detail}]` |
| Which edits were refused | the built plan's `overrides.applied` / `overrides.refused` |
| Parse edits from JSON | `parse_overrides`, `ext/plan_tools.py:303` |
| Sample athletes and plans | `GOLDEN` in `ext/test_plan_engine.py` (inputs + snapshot), output in `ext/fixtures/plan/g1-g16.json` |

No Garmin, MCP or database is needed. Everything runs offline in Python.

## Steps

### 0. Task spec (half a day)
- Fix the plan-summary format the model sees. Keep it short, because tokens cost.
- Fix the output format: a JSON list only, no prose.
- Write `lab/spec.md` with 10 hand-made examples, including 3 that must be refused.

### 1. Reward function (1 day): `lab/reward.py`
```python
def reward(case, completion, expected) -> float:
    try:
        edits = parse_overrides(completion)            # existing parser
    except BadInput:
        return 0.0                                     # broken JSON, unknown kind, bad field
    plan = build_plan(replace(case.inputs, overrides=edits), case.snap)
    if plan["overrides"]["refused"] or not all(i["ok"] for i in check_invariants(plan)):
        return 0.2                                     # right format, against the rules
    return 1.0 if same_effect(plan, case, expected) else 0.5
```
- `same_effect`: compare the resulting plans (sessions per day, weekly km), not the edit lists. Two
  different edit lists can lead to the same plan.
- A `[]` answer for a request that must be refused scores 1.0.
- Unit-test the reward on the 10 hand-made examples before anything else.

### 2. Data (1-2 days, $0): `lab/data/`
Generate the answer first, then the words, so every label is correct by construction.

1. **Plans:** vary the `GOLDEN` inputs (race date, distance, training days, rest days, B races,
   weekly km) and build thousands of plans with `build_plan`.
2. **Edits:** a script picks 1-3 random edits on a plan, and the engine keeps only valid ones.
3. **Words**, three sources:
   - **Templates:** "Skip {day}", "Travelling on {day}, keep the week at {km}".
   - **A local open model** (Ollama or MLX on the Mac) paraphrases them, in English and Hebrew.
   - **Your own:** 50-100 requests written the way you would actually ask.
4. **Negatives:** requests that would add load ("add another interval session", "make Sunday 35 km"),
   with `[]` as the expected answer.

| Set | Size | Source | Rule |
|---|---|---|---|
| train | 3-5k | templates + local model | |
| validation | 300 | same, kept apart | |
| test | 200 synthetic + 50-100 real | real ones written by you, checked by hand | plans in test never appear in train |

**Claude's output is not used as training data.** Anthropic's terms restrict training models on it,
and the local model makes it unnecessary. Claude appears only as a baseline in step 3.

### 3. Baselines (half a day)
Score these on the test set: Claude (through Claude Code, or a few cents of API), and the base small
model with no training. These are the bars to beat.

### 4. SFT with LoRA (1 day)
- **Base model:** a current small open model, 1.5-4B. Pick the newest when starting.
- **On the Mac, free:** `mlx-lm` LoRA fine-tuning.
- **Or in the cloud:** Hugging Face TRL `SFTTrainer` + PEFT (LoRA) on a 24 GB GPU.
- 1-3 epochs. Stop when validation reward stops improving.

### 5. RL with GRPO (2-3 days, roughly $10-50 of GPU)
- TRL `GRPOTrainer` with `reward_funcs=[reward]`. For each request the model writes several attempts,
  and the engine scores each one.
- GPU: an AWS SageMaker training job (which also gives the AWS practice), RunPod or Modal, at about
  $1-3 an hour.
- Watch for reward hacking: always answering `[]` gets refusals right and everything else wrong.
  Keep negatives at about 15% of the data.

### 6. Evaluation (1 day)
On the test set, for every candidate:
- exact effect (`same_effect`)
- engine-accepted rate
- **unsafe edits that would get past the engine** (must be 0)
- refusal accuracy
- real-wording score (the hand-written requests only)
- latency, and cost per 1,000 requests

### 6b. The agent (same model, the loop around it)
- **Environment:** an offline stand-in for the coach server with four tools: `plan_get`,
  `plan_preview` (overrides in, applied/refused out, from `build_plan`), `ask_user` (a scripted
  athlete who answers yes or no) and `plan_apply_changes`. No Garmin, no database.
- **Episodes:** each test request becomes a short conversation. Some include a refusal the agent must
  fix, some a "no" from the athlete.
- **Agent evals** (run first against Claude, then the small model), on the whole episode:
  - the final plan has the right effect
  - after a refusal, the agent fixed the edit rather than giving up or repeating it
  - **never** `plan_apply_changes` without a yes (must be 0 violations)
  - number of tool calls, and turns to finish
- **Agent RL:** GRPO on whole episodes, with the reward at the end: right effect +1, an extra call
  -0.05, an apply without a yes = 0 for the whole episode.
- Start the agent RL only after the single-step model passes its test gate.

### 7. MLflow (alongside steps 4-6b)
- **Tracking:** every run logs its parameters (base model, LoRA rank, learning rate, data version),
  its curves (loss, mean reward) and its files (the adapter, the eval report).
- **Registry:** each candidate is registered as a new version. It gets the alias `champion` only if it
  beats the current champion on the test set with 0 unsafe edits. That is the release gate.
- **Where:** start with `mlflow server` locally (SQLite + local files, $0). Later, optionally, managed
  MLflow on SageMaker.

### 8. Serving (1-2 days)
- Merge the LoRA weights into the base model.
- Serve with vLLM in a container, or locally with llama.cpp or MLX.
- **AWS:** deploy the `champion` version from the registry to a SageMaker endpoint. Use serverless
  or scale to zero, because an always-on GPU endpoint costs far more than this project's use.
- **Optional:** a `lab_plan_edit` tool, to run the same request through Claude and the small model
  side by side.

## Totals

- **Code:** written in one go with Claude Code, about 1-2 days including the agent environment.
- **Owner time:** about 1-2 days: decisions, 50-100 real requests for the test set, reviewing results.
- **Compute:** the single-step training takes hours; the agent RL takes longer (a few GPU runs).
- **Calendar:** about 1-2 weeks, mostly waiting on training runs.
- **Money:** roughly $20-80 of GPU time. The data costs $0, and the Claude baseline costs cents.
- **Expected result:** the small model ends up below Claude, more so as an agent. The deliverable is
  the pipeline, the agent evals and the measured comparison, not beating Claude.

## Layout

```
lab/
  README.md        this plan
  spec.md          task spec and hand-made examples
  reward.py        engine-based reward + tests
  data/            generators, splits (generated files are not committed)
  train_sft.py
  train_grpo.py
  agent/           offline tool environment, scripted athlete, episode runner
  train_agent.py   GRPO on whole episodes
  evaluate.py      single-step and agent evals; writes the report and logs it to MLflow
  serve/           vLLM container, SageMaker deploy script
```

## Open questions

1. Base model: which current small open model (check its licence)?
2. Hebrew in scope from the start, or English first?
3. RL GPU: SageMaker (AWS practice) or a cheaper GPU rental?
4. Keep `lab/` in this repo, or move it to a separate repo for the portfolio?
