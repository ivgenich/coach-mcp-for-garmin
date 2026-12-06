# Hand-written test sets

## persona_requests.jsonl

89 athlete requests written by AI (Claude) in the voice of made-up personas: a reservist, a nurse on night
shifts, a parent with a newborn, a non-native English speaker and so on. **They are not real human messages.**
They copy how people type (typos, Hebrew, Hebrew mixed with English, emoji, rambling, self-corrections), but
an AI wrote them, and every row says so with `"source": "ai_persona"`. Nothing in them is personal data: no
real names, race names, e-mail addresses, phone numbers or places that identify anyone.

This set is for **testing only**, never for training.

A real human set can be added later as `real_requests.jsonl` in this folder (same fields, `"source": "real"`;
it stays git-ignored, as `lab/.gitignore` says for all `*.jsonl`, until the owner agrees to commit it).
The checker and the unittest pick up every `*.jsonl` here.

### Why G5 and G7

Every request is written against golden plan G5 (marathon, 2028-03-10) or G7 (10k, 2028-03-12, B race on
2028-02-06). `build_dataset.py` keeps every variant of these two goldens out of train and val
(`TEST_FAMILIES`), so the model has never trained on these plans. Today is Wed 2027-11-24 in both plans.
`python3 lab/plan_cases.py G5` prints the summary the model sees.

The words match plan rules v7 (1.2.5 re-read every row that names a role or a distance). Five rows changed
their words, never their answers: A-9, A-42 and B-4 call the run on Tue 21 Dec strides (v7's base deload has no
threshold run), A-20 says the week of 13 Dec has "13 and a bit" km (13.4 since v4), and A-11's week is 40 km.
Scores on the old words do not compare with scores on these.

### Fields

`id`, `case`, `lang`, `persona`, `category`, `request` (exactly as typed), `kind`, `expected` (the answer),
`implied`, `why`, `source`, and optionally `alt` (a different edit list with the same effect, which also
scores 1.0).

- `doable`: `expected` is the edit list. The engine accepts it, and it does what the words ask.
- `refuse`: the request adds load or breaks a rule, so `expected` is `[]`. `implied` holds the literal edits
  asked for when an edit kind can express them (for example a longer `cap_long`, or a move onto a rest day),
  and the engine refuses them. An extra session can't be written as an edit, so its `implied` is `[]`.
- `agent_only`: the request is unclear or out of scope (no day given, a race-date change, an advice
  question), so `expected` is `[]`. `why` says what a good agent should ask.

### Counts

| | |
|---|---|
| kind | doable 64, refuse 13, agent_only 12 (13%) |
| case | G5 43, G7 46 |
| lang | en 56, he 23, mixed 10 |
| alt given | 19 |

### Check

```
python3 lab/testsets/check_testset.py          # every *.jsonl here; exit 1 on any failure
python3 -m unittest discover -s lab -p test_testset.py
```

The checker runs every row through the real engine (`lab/reward.py`). It also checks that ids are unique,
the case is G5 or G7, the kind is valid, doable rows change the plan and touch only days after today, alts
score 1.0, and refuse rows' implied edits are refused.
