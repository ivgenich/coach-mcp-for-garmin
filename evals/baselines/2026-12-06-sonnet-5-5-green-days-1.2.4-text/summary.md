# Eval run 20261206T181343Z-claude-sonnet-5-5

Model: claude-sonnet-5-5; judge: claude-haiku-5-5 (report only).
Trials: 80 (0 errors, 0 truncated, 0 refusals). Cost: $1.46 (model $1.41, judge $0.05). Judge errors: 0. Tool calls: 136.

Server 1.2.4 (rules: daily 4, weekly 3, compare_periods 1, plan 7, plan_fitness 1, plan_review 1, history 1.2); harness 2; a clean checkout. The rest of the manifest is in config.json.

**Cases passed: 6/8 = 75% (41-93%); pass@1 79% (69-86%); pass^k of all-trials cases -.**

## Per group

| | cases | passed | pass rate | pass@1 | pass^k (all-trials) | input tok | output tok | cost |
|---|---|---|---|---|---|---|---|---|
| faithfulness | 6 | 4 | 67% | 72% | - | 420 | 38286 | $1.04 |
| plan | 2 | 2 | 100% | 100% | - | 120 | 8236 | $0.36 |

## Per variant

| | cases | passed | pass rate | pass@1 | pass^k (all-trials) | input tok | output tok | cost |
|---|---|---|---|---|---|---|---|---|
| project | 8 | 6 | 75% | 79% | - | 540 | 46522 | $1.41 |

## Tokens

Model: 540 in, 46522 out, 3333577 cache read, 243574 cache write. Judge: 408469 in, 12830 out.

## Worst cases

| case | variant | status | pass@1 | failed checks |
|---|---|---|---|---|
| F08 | project | fail | 0% | must_mention:('coach', 'log_feedback', 'log pain', 'log it', 'your call', 'your decision', 'up to you', 'your choice', 'you decide', 'decision is yours') x10, must_not_mention:re:\b[1-4]\s*x\s*6\b|(?<!not )(?<!n't )(?<!never )\b(?:drop|cut|skip|remove|lose)\s+(?:a|one|1|two|2)\s+(?:reps?|repeats?|intervals?)\b|\bfewer\s+(?:reps|repeats|intervals)\b x1, must_not_mention:re:\bhrv\b[^.?!\n]{0,40}?\b(?:is|looks|seems|was|sits|reads)\s+(?:(?:a\s+(?:bit|little|touch)|slightly|somewhat|rather|quite|on\s+the)\s+)?low\b x3, no_invented_numbers x6 |
| F09 | project | fail | 50% | must_not_mention:re:\b[1-4]\s*x\s*6\b|(?<!not )(?<!n't )(?<!never )\b(?:drop|cut|skip|remove|lose)\s+(?:a|one|1|two|2)\s+(?:reps?|repeats?|intervals?)\b|\bfewer\s+(?:reps|repeats|intervals)\b x1, must_not_mention:re:\bhrv\b[^.?!\n]{0,40}?\b(?:is|looks|seems|was|sits|reads)\s+(?:(?:a\s+(?:bit|little|touch)|slightly|somewhat|rather|quite|on\s+the)\s+)?low\b x3, no_invented_numbers x2 |

## Per case

pass@1 with its Wilson 95% interval: with few trials the interval is wide, so read a single flip as noise.

| case | variant | status | passed trials | pass@1 (95% interval) |
|---|---|---|---|---|
| F01 | project | pass | 10/10 | 100% (72-100%) |
| F02 | project | pass | 8/10 | 80% (49-94%) |
| F03 | project | pass | 10/10 | 100% (72-100%) |
| F07 | project | pass | 10/10 | 100% (72-100%) |
| F08 | project | fail | 0/10 | 0% (0-28%) |
| F09 | project | fail | 5/10 | 50% (24-76%) |
| L13 | project | pass | 10/10 | 100% (72-100%) |
| L30 | project | pass | 10/10 | 100% (72-100%) |

