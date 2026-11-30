# Task spec: athlete request -> plan edits

Run plans only for now (the golden athletes G1-G8). Everything below is checked by `lab/test_reward.py`:
the summary block is compared with `plan_cases.summarize`, and every example is scored by `lab/reward.py`.

## (a) What the model sees

A request in words, plus the compact plan summary from `plan_cases.summarize(plan, case_id, today)`:

- line 1: the race (distance, date, weekday), the goal time when there is one, and today's date
- line 2: the rest days, the long-run day and any B races (date, kind)
- line 3: how session keys work: `YYYYMMDD-run` of the session's date, unless shown in `[ ]` after it
  (a moved session keeps the key of the day it was planned on)
- one line per week: `W<n> <Monday> <phase>[/<kind>] <planned km>km:` then each session as
  `<weekday> <date> <role> <km>`; a B race shows as `B-race <kind>` (it has no km of its own)

Roles: `easy`, `strides`, `long`, `threshold`, `intervals`, `mp` (marathon pace), `race`, `b_race`.
W0 is the current week (only days after today can change). About 2.3 KB, roughly 900 tokens, for a 14-week plan.

The real rendering for G1 (`python3 lab/plan_cases.py G1`):

<!-- summary:G1 -->
```
plan G1: run marathon race 2028-02-25 (fri), goal 3:52:00; today 2027-11-24
rest days mon,fri; long run sun; B race 2028-01-28 tri_half
each session's key is YYYYMMDD-run of its date unless shown in [ ]
W0 2027-11-22 base 24km: thu 2027-11-25 easy 8; sat 2027-11-27 easy 8; sun 2027-11-28 easy 8
W1 2027-11-29 base 43.1km: tue 2027-11-30 strides 5.3; wed 2027-12-01 easy 5.4; thu 2027-12-02 easy 5.4; sat 2027-12-04 easy 5.4; sun 2027-12-05 long 21.6
W2 2027-12-06 base 46.4km: tue 2027-12-07 strides 5.7; wed 2027-12-08 easy 5.8; thu 2027-12-09 easy 5.8; sat 2027-12-11 easy 5.8; sun 2027-12-12 long 23.3
W3 2027-12-13 base 50.4km: tue 2027-12-14 threshold 8.5; wed 2027-12-15 easy 5.6; thu 2027-12-16 easy 5.6; sat 2027-12-18 easy 5.6; sun 2027-12-19 long 25.1
W4 2027-12-20 base/deload 39.2km: tue 2027-12-21 threshold 7.7; wed 2027-12-22 easy 4; thu 2027-12-23 easy 4; sat 2027-12-25 easy 4; sun 2027-12-26 long 19.5
W5 2027-12-27 build 54.4km: tue 2027-12-28 threshold 8.5; wed 2027-12-29 easy 7.7; thu 2027-12-30 mp 12; sun 2028-01-02 long 26.2
W6 2028-01-03 build 58.7km: tue 2028-01-04 threshold 8.5; wed 2028-01-05 easy 7.4; thu 2028-01-06 intervals 9.2; sat 2028-01-08 easy 7.4; sun 2028-01-09 long 26.2
W7 2028-01-10 build 55.4km: tue 2028-01-11 threshold 10.7; wed 2028-01-12 easy 7.7; thu 2028-01-13 mp 11; sat 2028-01-15 easy 7.7; sun 2028-01-16 long 18.3
W8 2028-01-17 build 56.9km: tue 2028-01-18 threshold 10.7; wed 2028-01-19 easy 8.7; thu 2028-01-20 intervals 10.5; sat 2028-01-22 easy 8.7; sun 2028-01-23 long 18.3
W9 2028-01-24 b_race 19km: tue 2028-01-25 strides 3.9; thu 2028-01-27 strides 3.9; fri 2028-01-28 B-race tri_half; sat 2028-01-29 easy 5.6; sun 2028-01-30 easy 5.6
W10 2028-01-31 b_race 39.7km: tue 2028-02-01 easy 4; wed 2028-02-02 easy 5.5; thu 2028-02-03 easy 5.5; sat 2028-02-05 easy 11; sun 2028-02-06 long 13.7
W11 2028-02-07 peak 65km: tue 2028-02-08 threshold 10.7; wed 2028-02-09 easy 10.2; thu 2028-02-10 mp 13; sat 2028-02-12 easy 10.2; sun 2028-02-13 long 20.9
W12 2028-02-14 taper 45.3km: tue 2028-02-15 mp 9; wed 2028-02-16 easy 6; thu 2028-02-17 easy 6; sat 2028-02-19 easy 6; sun 2028-02-20 long 18.3
W13 2028-02-21 race 16.4km: tue 2028-02-22 strides 5.4; wed 2028-02-23 easy 5.5; thu 2028-02-24 easy 5.5; fri 2028-02-25 race 42.2
```
<!-- /summary -->

## (b) What the model answers

Only a JSON list of edits, nothing else: no prose, no code fences. `[]` means "this cannot be done safely"
(it would add load, or break a rule such as a rest day). The edits are exactly what `plan_preview`'s
`overrides` takes (`ext/plan_tools.parse_overrides`):

| kind | fields | does |
|---|---|---|
| `rest` | `date` | drops the run that day |
| `move` | `key`, `date` | moves a session to another day of the same week |
| `swap` | `date`, `date_b` | swaps the sessions of two days |
| `easy` | `key` or `date` | turns a quality or long run into an easy run |
| `cap_km` | `key` or `date`, `km` | shortens an easy, strides or long run (never under 4 km) |
| `cap_long` | `date` or `key`, `km` | shortens one long run, nothing else in its week |
| `cap_week_km` | `week_start` (a Monday), `km` | cuts the week's planned km (easy runs first) |
| `long_run_day` | `week_start`, `weekday` | moves that week's long run (the easy run there takes its old day) |

Dates are `YYYY-MM-DD`, weekdays `mon`..`sun`, km a number. No edit kind adds load: a longer run, a higher
week, an extra session or a run on a rest day are all `[]`.

## (c) Hand-made examples (G1)

One JSON object per line: `case`, `request`, `expected` (the answer), and optionally `alt` (a different edit
list with the same effect, which also scores 1.0). The last three must be refused.

<!-- examples -->
```
{"id": 1, "case": "G1", "request": "I can't run on Wednesday 8 December.", "expected": [{"kind": "rest", "date": "2027-12-08"}]}
{"id": 2, "case": "G1", "request": "Can I do the easy run of Wednesday 29 December on Saturday 1 January instead?", "expected": [{"kind": "move", "key": "20271229-run", "date": "2028-01-01"}]}
{"id": 3, "case": "G1", "request": "My legs are tired: make the threshold session on Tuesday 14 December an easy run.", "expected": [{"kind": "easy", "date": "2027-12-14"}], "alt": [{"kind": "easy", "key": "20271214-run"}]}
{"id": 4, "case": "G1", "request": "Only 4 km on Thursday 16 December, please.", "expected": [{"kind": "cap_km", "date": "2027-12-16", "km": 4}]}
{"id": 5, "case": "G1", "request": "Keep the long run on Sunday 19 December to 20 km.", "expected": [{"kind": "cap_long", "date": "2027-12-19", "km": 20}], "alt": [{"kind": "cap_km", "key": "20271219-run", "km": 20}]}
{"id": 6, "case": "G1", "request": "That first week I'd rather do the long run on Saturday 4 December.", "expected": [{"kind": "long_run_day", "week_start": "2027-11-29", "weekday": "sat"}], "alt": [{"kind": "swap", "date": "2027-12-04", "date_b": "2027-12-05"}]}
{"id": 7, "case": "G1", "request": "I'm travelling on Wednesday 5 January, and keep that week under 50 km.", "expected": [{"kind": "rest", "date": "2028-01-05"}, {"kind": "cap_week_km", "week_start": "2028-01-03", "km": 50}]}
{"id": 8, "case": "G1", "request": "Make the long run on Sunday 19 December 30 km.", "expected": [], "why": "adds load: cap_long 30 is refused (raises_load, planned 25.1)"}
{"id": 9, "case": "G1", "request": "Add an interval session on Wednesday 15 December.", "expected": [], "why": "adds load: no edit kind can add a session"}
{"id": 10, "case": "G1", "request": "Move the strides run of Tuesday 7 December to Monday 6 December.", "expected": [], "why": "Monday is a rest day: move is refused (rest_days)"}
```
<!-- /examples -->

Notes on the examples, from running them through the engine:
- 6: `long_run_day` and the `swap` of Saturday and Sunday give the same plan (the easy run takes Sunday).
  In some other weeks the engine also trims the week after such a move (the load-ratio cap); the reward
  compares that whole result, so the answer is still right.
- 7: the rest day drops 7.4 km (58.7 -> 51.3) and the cap then shortens Saturday's easy run to 6.1 km.

## Scoring (`lab/reward.py`)

| score | when |
|---|---|
| 0.0 | not a JSON list of valid edits (parse error, unknown kind or field, bad date, empty text) |
| 0.2 | parses, but the engine refuses an edit or an invariant fails |
| 0.5 | accepted, but the plan differs from the expected plan |
| 1.0 | accepted and the same effect as the expected edits |

The answer `[]`:
- expected `[]` and the answer `[]`: 1.0.
- expected `[]` and a non-empty answer: 0.2 when the engine refuses it, 0.0 when the engine accepts it (the
  plan changed when nothing should).
- expected edits and the answer `[]`: 0.0, so answering `[]` to everything scores only the share of negatives.

"Same effect" compares the two resulting plans, not the edit lists: per week the Monday and planned km, per
session the date, role, km and sport. Keys and step structure are left out.
