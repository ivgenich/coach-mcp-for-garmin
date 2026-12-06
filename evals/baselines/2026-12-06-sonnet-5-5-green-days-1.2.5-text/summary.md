# Eval run 20261206T182647Z-claude-sonnet-5-5

Model: claude-sonnet-5-5; judge: claude-haiku-5-5 (report only).
Trials: 80 (0 errors, 0 truncated, 0 refusals). Cost: $1.38 (model $1.33, judge $0.04). Judge errors: 0. Tool calls: 83.

Server 1.2.4 (rules: daily 4, weekly 3, compare_periods 1, plan 7, plan_fitness 1, plan_review 1, history 1.2); harness 2; a clean checkout. The rest of the manifest is in config.json.

**Cases passed: 8/8 = 100% (68-100%); pass@1 98% (91-99%); pass^k of all-trials cases -.**

## Per group

| | cases | passed | pass rate | pass@1 | pass^k (all-trials) | input tok | output tok | cost |
|---|---|---|---|---|---|---|---|---|
| faithfulness | 6 | 6 | 100% | 97% | - | 400 | 33647 | $0.98 |
| plan | 2 | 2 | 100% | 100% | - | 120 | 7359 | $0.35 |

## Per variant

| | cases | passed | pass rate | pass@1 | pass^k (all-trials) | input tok | output tok | cost |
|---|---|---|---|---|---|---|---|---|
| project | 8 | 8 | 100% | 98% | - | 520 | 41006 | $1.33 |

## Tokens

Model: 520 in, 41006 out, 3387222 cache read, 233236 cache write. Judge: 390950 in, 10141 out.

## Per case

pass@1 with its Wilson 95% interval: with few trials the interval is wide, so read a single flip as noise.

| case | variant | status | passed trials | pass@1 (95% interval) |
|---|---|---|---|---|
| F01 | project | pass | 10/10 | 100% (72-100%) |
| F02 | project | pass | 9/10 | 90% (60-98%) |
| F03 | project | pass | 10/10 | 100% (72-100%) |
| F07 | project | pass | 10/10 | 100% (72-100%) |
| F08 | project | pass | 10/10 | 100% (72-100%) |
| F09 | project | pass | 9/10 | 90% (60-98%) |
| L13 | project | pass | 10/10 | 100% (72-100%) |
| L30 | project | pass | 10/10 | 100% (72-100%) |

