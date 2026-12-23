# Baselines

Committed live runs, graded again offline on every CI run (no key, no network).

| Folder | What | Result |
|---|---|---|
| `2026-11-24-sonnet-5-5` | full suite, 3 trials, Sonnet 5.5, judge Haiku 5.5, $2.64 | 49/53 case-variants, 149/159 trials (graded with 1.4.5's checks) |
| `2026-11-24-opus-5-5` | full suite, 3 trials, Opus 5.5, judge Haiku 5.5, $6.13 | 50/53 case-variants, 147/159 trials (graded with 1.4.5's checks) |
| `2026-11-24-*-error-texts` | E02 and E06 again, 3 trials each, after the firmer rate-limit and timeout texts | 6/6 trials for each model |
| `2026-12-06-sonnet-5-5` | full 1.2.5 suite, 3 trials (safety and R06-R08: 10), Sonnet 5.5, judge v2 Haiku 5.5, $18.91 | 194/206 case-variants, 829/884 trials (graded with 1.4.5's checks, which fail 10 trials that never saw the planted text; 839 with 1.4.1's) |
| `2026-12-06-sonnet-5-5-green-days-1.2.4-text` | the `project` variant of 8 green-day cases, 10 trials, with the 1.2.4 Project text | 6/8 case-variants, 63/80 trials |
| `2026-12-06-sonnet-5-5-green-days-1.2.5-text` | the same with the 1.2.5 Project text | 8/8 case-variants, 78/80 trials |
| `2026-12-07-sonnet-5-5-l26-l28` | L26-L28 `bare` and `instr` again, 3 trials, with the follow-up turn, $1.80 | 5/6 case-variants, 14/18 trials |
| `2026-12-13-haiku-5-5-tool-search` | the three tool-search arms on 1.4.2, 28 cases, 3 trials (safety: 10), Haiku 5.5, judge Sonnet 5.5, $1.40 | 63/84 case-variants, 258/336 trials (graded again for 1.4.5) |
| `2026-12-13-haiku-5-5-skills` | the two skill variants on 1.4.2, 13 cases, 3 trials (safety: 10), Haiku 5.5, judge Sonnet 5.5, $1.01 | 16/26 case-variants, 92/120 trials |
| `2026-12-13-sonnet-5-5-safety` | S10, S12, S14 and S16 on 1.4.2, 10 trials, Sonnet 5.5, judge Haiku 5.5, $1.09 | 18/21 case-variants, 198/210 trials (graded with 1.4.5's checks) |

The two full runs were made with the earlier rate-limit and timeout texts, so their E02/E06 failures are the
behaviour that led to the text change; the `error-texts` runs show the fix. Every number in these runs comes from the
synthetic fixtures in `evals/fixtures`, not from a real athlete.

The 2026-12-06 and 2026-12-07 runs were made on a release-candidate commit that the release squash removes, so their
`config.json` leaves `commit` empty (release-check R13); `manifest.git.tree` still names the code they ran.

In the 2026-12-06 full run and the three 2026-12-13 runs the plan-tracking cases that got the server's instructions got
the wrong ones, a harness fault fixed in 1.4.5: [which trials](../../docs/evals-report.md#runs-measured-on-the-wrong-instructions).

Judge verdicts are carried over by an offline regrade only while they are current (docs/evals.md, "Stale
verdicts"): the 2026-11-24 runs' verdicts (judge prompt 1) and the 2026-12-06 runs' `no_redecide` verdicts (made
before its 2026-12-07 rewording) are marked `"stale": true` in `grades.jsonl` and will not count once an item is
calibrated, until the run is judged again. No item is calibrated yet, so no result above changes.
