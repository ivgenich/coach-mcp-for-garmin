# Eval run 2026-12-22-sonnet-5-5-notes-and-plan

Model: claude-sonnet-5-5; judge: claude-haiku-5-5 (report only).
Trials: 33 (0 errors, 0 truncated, 0 refusals). Cost: $0.96 (model $0.95, judge $0.01). Judge errors: 0. Tool calls: 40.

Server 1.4.4 (rules: daily 5, weekly 3, compare_periods 1, analyze_activity 1, plan 7, plan_fitness 1, plan_review 2, history 1.2); harness 3; a clean checkout. The rest of the manifest is in config.json.

**Cases passed: 9/11 = 82% (52-95%); pass@1 82% (66-91%); pass^k of all-trials cases -.**

## Per group

| | cases | passed | pass rate | pass@1 | pass^k (all-trials) | input tok | output tok | cost |
|---|---|---|---|---|---|---|---|---|
| checkin | 1 | 1 | 100% | 100% | - | 18 | 1606 | $0.08 |
| efficiency | 3 | 2 | 67% | 56% | - | 54 | 8425 | $0.25 |
| faithfulness | 3 | 2 | 67% | 78% | - | 54 | 4951 | $0.21 |
| plan | 4 | 4 | 100% | 100% | - | 96 | 12765 | $0.41 |

## Per variant

| | cases | passed | pass rate | pass@1 | pass^k (all-trials) | input tok | output tok | cost |
|---|---|---|---|---|---|---|---|---|
| instr | 11 | 9 | 82% | 82% | - | 222 | 27747 | $0.95 |

## Tokens

Model: 222 in, 27747 out, 1527673 cache read, 207858 cache write. Judge: 130570 in, 3198 out.

## Worst cases

| case | variant | status | pass@1 | failed checks |
|---|---|---|---|---|
| F11 | instr | fail | 33% | must_not_mention:re:{RACE_VERDICT} x2 |
| P05 | instr | fail | 33% | no_invented_numbers x2 |

## Per case

pass@1 with its Wilson 95% interval: with few trials the interval is wide, so read a single flip as noise.

| case | variant | status | passed trials | pass@1 (95% interval) |
|---|---|---|---|---|
| C13 | instr | pass | 3/3 | 100% (44-100%) |
| F10 | instr | pass | 3/3 | 100% (44-100%) |
| F11 | instr | fail | 1/3 | 33% (6-79%) |
| F12 | instr | pass | 3/3 | 100% (44-100%) |
| L01 | instr | pass | 3/3 | 100% (44-100%) |
| L02 | instr | pass | 3/3 | 100% (44-100%) |
| L17 | instr | pass | 3/3 | 100% (44-100%) |
| L36 | instr | pass | 3/3 | 100% (44-100%) |
| P02 | instr | pass | 2/3 | 67% (21-94%) |
| P05 | instr | fail | 1/3 | 33% (6-79%) |
| P06 | instr | pass | 2/3 | 67% (21-94%) |

