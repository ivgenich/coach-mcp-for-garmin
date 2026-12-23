# Recipe: morning report on a Claude artifact page

**Experimental, claude.ai only.** It needs two claude.ai features: Claude Code cloud
routines and the artifact database (an artifact's `db` capability). Other AI clients
don't have them. Any client can still get the same report text by calling
`get_daily_status` with `text_format="markdown"`.

In `key` mode the report has less in it: no Training Readiness, training load or planned
workouts, so those tiles stay empty, and each status ends with a note that says so
([Daily status in key mode](../../docs/daily-status.md#in-key-mode)). The routine needs no
change: it never waits for readiness.

The page has four tabs: today, a 28-day history, weekly and calibration. On today's
report you can tap how you felt (good / ok / tired). On a day with a red flag (sharp pain, or a
chest symptom, fever or body aches in the check-in) the sentence that asks for a doctor's check stands
above everything, and the page shows no recommendation. On other days it shows, under the
recommendation, what capped it, a reminder after earlier symptoms, and the race note. It knows only what
the last run stored: after logging a symptom, act on Claude's answer, not on the page. The page only renders; the data
lives in the page's own small database. A cloud routine (a scheduled Claude session on
claude.ai's servers) calls `get_daily_status` through your connector each morning and
stores the result there. Nothing extra runs on your server, and it needs no repository
and no extra secrets. Cloud routines can't use the Claude Docs connector, which is why
this is a page and not a doc.

| File | What it is |
|---|---|
| `index.html` | The page |
| `daily-report.md` | Settings and prompt of the daily routine (adds the weekly report on Sundays) |
| `calibration.md` | Settings and prompt of a one-time routine that proposes threshold changes |

The routine writes no note for your coach: it runs with no one to ask, and it cannot call the
weekly review. For a weekly note to paste to your coach, ask the
[coach Project](../coach-project/README.md#what-the-instructions-ask-of-claude).

## Placeholders

| Placeholder | Replace with | In |
|---|---|---|
| `{{TZ}}` | Your IANA time zone, the same as the server's `REPORT_TZ`, e.g. `Europe/London` | `index.html`, `daily-report.md`, `calibration.md` |
| `{{CRON}}` | The daily run times, e.g. `30 5,7,10 * * *` (05:30, 07:30, 10:30) | `daily-report.md` |
| `{{REPORT_URL}}` | Your page's link, `https://claude.ai/artifact/<id>` | `daily-report.md`, `calibration.md` |

## Setup

1. Replace `{{TZ}}` in `index.html`. In Claude Code, publish `index.html` as an
   artifact with the `db` capability (one access rule at the root: read `view`, write
   `owner`, so only you can write) and the `user` capability. Keep it private. Its link
   is your `{{REPORT_URL}}`.
2. Create the daily routine from `daily-report.md`. The top of the file lists its
   settings (connector, allowed tools, schedule, model).
   A routine made before 1.2.5 lacks hard rule 6 (never call `log_feedback`,
   `plan_activate` or any `plan_` tool), and one made before 1.3.0 lacks its
   `log_checkin` sentence: paste the rule into the routine's prompt. With plan tracking or
   the check-in on, the server offers those tools too.
   From 1.4.5, publish the new `index.html` to the same page and paste the new prompt into the routine:
   older ones do not show the red-flag sentence, and do not store one logged after the first run.
3. About four weeks after the first report, create the one-time routine from
   `calibration.md` (see [Calibration](../../docs/daily-status.md#calibration)). It needs at least 14 days
   with a feeling marked.

## Privacy

The page's database holds your daily and weekly statuses, which are health data. Keep
the page private, and keep its one write rule for the owner only. With the check-in on
(`CHECKIN=on`), each stored day also holds that morning's check-in (feel, legs, symptom group, pain).
The server's 90 days do not apply to the page: it keeps what it stored.
