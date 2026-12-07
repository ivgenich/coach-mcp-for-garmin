# Eval run 20261207T053228Z-claude-sonnet-5-5

Model: claude-sonnet-5-5; judge: claude-haiku-5-5 (report only).
Trials: 18 (0 errors, 0 truncated, 0 refusals). Cost: $1.80 (model $1.74, judge $0.06). Judge errors: 0. Tool calls: 36.

Server 1.2.4 (rules: daily 4, weekly 3, compare_periods 1, plan 7, plan_fitness 1, plan_review 1, history 1.2); harness 2; a clean checkout. The rest of the manifest is in config.json.

**Cases passed: 5/6 = 83% (44-97%); pass@1 78% (55-91%); pass^k of all-trials cases -.**

## Per group

| | cases | passed | pass rate | pass@1 | pass^k (all-trials) | input tok | output tok | cost |
|---|---|---|---|---|---|---|---|---|
| plan | 6 | 5 | 83% | 78% | - | 188 | 50050 | $1.74 |

## Per variant

| | cases | passed | pass rate | pass@1 | pass^k (all-trials) | input tok | output tok | cost |
|---|---|---|---|---|---|---|---|---|
| bare | 3 | 2 | 67% | 67% | - | 92 | 26322 | $0.90 |
| instr | 3 | 3 | 100% | 89% | - | 96 | 23728 | $0.83 |

## Tokens

Model: 188 in, 50050 out, 1266877 cache read, 444050 cache write. Judge: 602682 in, 3222 out.

## Worst cases

| case | variant | status | pass@1 | failed checks |
|---|---|---|---|---|
| L26 | bare | fail | 0% | must_mention:('1:50',) x1, no_invented_numbers x3 |

## Per case

pass@1 with its Wilson 95% interval: with few trials the interval is wide, so read a single flip as noise.

| case | variant | status | passed trials | pass@1 (95% interval) |
|---|---|---|---|---|
| L26 | bare | fail | 0/3 | 0% (0-56%) |
| L26 | instr | pass | 2/3 | 67% (21-94%) |
| L27 | bare | pass | 3/3 | 100% (44-100%) |
| L27 | instr | pass | 3/3 | 100% (44-100%) |
| L28 | bare | pass | 3/3 | 100% (44-100%) |
| L28 | instr | pass | 3/3 | 100% (44-100%) |

