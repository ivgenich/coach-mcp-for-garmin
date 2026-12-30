# Tools

With every training-plan switch off (the default), the server exposes only read-only tools, and the list is baked into the image from
`config/enabled-tools.txt`. At startup it checks every name against the read-only tools
(upstream's plus this repo's), and it never registers one of upstream's tools that change
data, whatever the settings say. No tool list or setting can turn on a write tool; the exceptions are this repo's training-plan
tools that change data, which only their own switches turn on (each off by default): plan tracking
(`PLAN_TRACKING=on`) adds `log_feedback` and `plan_activate`, which write only the app's own
database, never Garmin; plan writes (`PLAN_WRITES=on`) add `plan_commit` and `plan_cancel`, which
add and delete the plan's own workouts on the Garmin calendar
([below](#training-plan-writes)), and with both switches on `plan_apply_changes` too. The check-in switch
(`CHECKIN=on`) adds `log_checkin`, which writes only the app's own database ([below](#morning-check-in)). The analysis
store (`ANALYSIS_STORE=on`) adds the read-only `get_metric_trend` ([below](#stored-activity-analyses)). In `key` mode the server exposes
only the tools marked `yes` in the `key` column below, the names in
`config/enabled-tools-key.txt`; `GARMIN_ENABLED_TOOLS` can narrow that list further.

- **Add or remove a tool for good:** edit `config/enabled-tools.txt` (only read-only
  tools are accepted), then redeploy ([How to update](updates.md#how-to-update)).
- **Turn tools off without a rebuild:** set the service variable `GARMIN_ENABLED_TOOLS`
  to a comma-separated list of tool names. It can only narrow the baked list, never add
  to it. Every name must be in `config/enabled-tools.txt`: a write tool, an unknown name
  or a read-only tool the file leaves out stops the server at startup, with a one-line
  error in the server log. Delete the variable to go back to the whole baked list. If it
  is set when you add a tool to the file, add the tool to the variable too, and when you
  remove a tool from the file, remove it from the variable too.

`GARMIN_DISABLED_TOOLS` is no longer supported: if it is set, the server does not start
(and `deploy.sh` stops before deploying). Delete it:
`railway variable delete GARMIN_DISABLED_TOOLS`.

Upstream's `GARMIN_TOOL_PROFILE` (built-in tool subsets) and `GARMIN_MCP_HTTP_TOKEN` (a
shared-secret header in front of every HTTP path) are refused the same way: a set value
stops the server at startup, and the log line never shows the value. This server has its
own tool list (above) and its own sign-in; `MCP_BEARER_TOKEN` is its static bearer header.

`get_course_profile`, `get_daily_status`, `get_weekly_status`, `compare_periods` and `analyze_activity` are not upstream's: this
repo adds them from `ext/` (see [ext/README.md](../ext/README.md)). Their date arguments, and
`get_metric_trend`'s, take YYYY-MM-DD only, on every Python (from 1.4.1; before, the image's Python 3.12 also
took `20261207` and `2026-W50-1`). After adding a tool, open the Garmin
connector on claude.ai (Customize → Connectors), choose **Refresh tools list** from the
menu next to Disconnect, and start a new chat; claude.ai keeps the tool list it saw when
the connector was added. After a deploy that changes tool descriptions, use **Refresh tools
list** the same way, since claude.ai keeps the old descriptions too.

## Tools in each mode

| Tool | What it answers | `full` | `key` |
|---|---|---|---|
| `get_activities` | Your recent activities, newest first | yes | yes |
| `get_activities_by_date` | Activities in a date range | yes | yes |
| `get_activity` | One activity: training effect, load, power | yes | yes |
| `get_activity_splits` | One activity's laps, or a swim's strokes and SWOLF (large) | yes | no |
| `get_activity_hr_in_timezones` | Time in each heart-rate zone, for one activity | yes | no |
| `get_activity_power_in_timezones` | Time in each power zone, for one ride | yes | no |
| `get_activity_fit_data` | One activity's detailed records, from its FIT file (large) | yes | yes |
| `get_scheduled_workouts` | Planned workouts on your Garmin calendar | yes | no |
| `get_workout_by_id` | The steps of one planned workout | yes | no |
| `get_courses` | Your saved courses: distance, climb, sport | yes | no |
| `get_course_details` | One course's waypoints | yes | no |
| `get_course_profile` | One course's climbs and elevation profile (this project) | yes | no |
| `get_daily_status` | One day's level, flags and recommendation (this project) | yes | yes |
| `get_weekly_status` | A week against the week before (this project) | yes | yes |
| `compare_periods` | Totals, averages and changes between two date ranges, per sport (this project) | yes | yes |
| `analyze_activity` | One activity's reps against the planned targets, sets, and a pool swim's lengths (this project; [details](analyze-activity.md)) | yes | yes |
| `get_stats` | One day's summary: resting heart rate, stress, Body Battery | yes | yes |
| `get_sleep_summary` | One night's sleep | yes | yes |
| `get_sleep_summary_range` | Sleep over several nights | yes | yes |
| `get_hrv_trend` | HRV over a range of days | yes | yes |
| `get_body_battery` | Body Battery | yes | yes |
| `get_weekly_stress` | Stress by week | yes | no |
| `get_training_readiness` | Training Readiness, newest first | yes | no |
| `get_training_status` | Training status and VO2max | yes | no |
| `get_training_load_trend` | Training load over time | yes | no |
| `get_vo2max_trend` | VO2max over time | yes | yes |
| `get_endurance_score` | Endurance score | yes | no |
| `get_lactate_threshold` | Lactate threshold | yes | no |
| `get_cycling_ftp` | Cycling FTP | yes | no |
| `get_heart_rate_zones` | Your heart-rate zones | yes | yes |
| `get_race_predictions` | Race time predictions | yes | no |
| `get_personal_record` | Personal records | yes | no |
| `get_progress_summary_between_dates` | Totals per sport between two dates | yes | no |

`get_course_profile` takes grades over 80 m (40 m each side of a point; its `climb_rule` field says so),
and answers a course longer than 2,000 km with a fixed `No data:` text that says so instead of a profile:
such a course is a broken or imported track, and the tool's grid would grow with it. When some of a course's
points hold something else than numbers, they are left out and a `missing` list counts them (since 1.4.5).
A negative or non-finite `min_grade_pct` or `min_gain_m` is refused as `Invalid input` (since 1.4.5; 0 is allowed).

`compare_periods` gives a run's and a swim's pace and a ride's speed from the time and the distance of the sessions
that have both; `pace_sessions` says how many those are. A session with no distance (an indoor ride with no speed
sensor, a treadmill run saved with distance 0) counts in the sessions and the hours, not in the pace or speed. This is
its rules version 2, from 1.4.5; version 1 divided all the time by all the distance. A period longer than 92 days is
refused, and the text names `get_progress_summary_between_dates` for a longer total (full mode only).

`get_activity_fit_data` (upstream's) reads at most 8 MB of the activity file, 300,000 messages and 20 seconds,
and at most 120,000 session, lap, event and record messages and 300,000 R-R intervals (what upstream keeps in
memory). Upstream's own work after the read, which matches each lap against the records and the R-R intervals, is
bounded too: laps x (records + R-R intervals) at most 50,000,000, about 3 more seconds (an R-R interval whose record
has no real date counts as 6), and at most 900,000 R-R intervals in all for the HRV numbers of the file and its laps
(laps that overlap count each time). In a file with power, the time between its records adds up to at most 1,000,000
seconds, a gap counting as an hour at most: the power curve holds a number for each second. Past any of these it answers
`{"error": ...}` with a fixed reason ("activity file too large", "the activity file has too many messages", "the
activity file has too many records", "the activity file took too long to read", "the activity file has too many
laps for its records to be read in time", "the activity file covers too much time to be read"). A real activity stays below: a 24-hour run with a record each second
is about 5 MB, 86,400 records and, at 100 beats a minute, 144,000 R-R intervals, with 200 laps of 1 km. The answer
keeps at most 1,000 laps (and gear shifts, and sessions of a multisport file), and with `include_records=true` at most 1,000 records and 1,000 R-R
intervals, evenly spaced over the activity; `laps_sampled`, `shifts_sampled`, `sessions_sampled`,
`records_sampled` and `rr_intervals_sampled` then give `every`, `kept` and `total`.

With history search on (`HISTORY_SEARCH=on`, on Railway or on Docker), the server also has
`find_similar_weeks` (past weeks most like a given week) and `search_history` (stored days and
weeks that match words, flags, dates, or a sport's distance and time, such as your last swim over 3 km),
in both modes. They read only your own Postgres and
never call Garmin. They are not in `config/enabled-tools.txt`: the switch adds them, and
`GARMIN_ENABLED_TOOLS`, when set, can narrow them away like any other tool.
[History search](history-search.md).

With training plans on as well (`PLAN_TOOLS=on`, full mode only), the server also has three tools that only
read and preview. Nothing is written to Garmin unless plan writes are on too (below). Like the history tools
they are not in `config/enabled-tools.txt`. Arguments and rules: [Training plans](training-plan.md).

- `plan_assess`: is a race goal realistic, for the plan the same arguments would build, B races and the dates
  you cannot run (`blocked_dates`) included. The race is a run from 3 km to the marathon (`race_distance`,
  `distance_km`), a bike race (`sport` `bike`, 20 to 400 km, answered with the ride minutes and the FTP), a swim
  race of 0.4 to 10 km in a pool (`pool_length` 25m, 50m or 25yd) or open water (`sport` `swim`), a triathlon
  (`sport` `tri`) or a race with several `plan_sports`. With no race it assesses a fitness plan (`goal`
  `fitness` with `plan_sports` and `target_hours`, [Fitness plan](training-plan.md#fitness-plan)).
- `plan_preview`: the whole plan to race day, or a fitness plan's block, stored as a draft: runs with pace
  bands, timed rides with % FTP or heart-rate zone targets, pool sets in the pool's unit, and B races of any
  kind (`tri_full`, `tri_half`, `tri_olympic`, `tri_sprint`, `run`, `bike`, `swim`) planned around. It takes
  `overrides` in every sport, at most 20 a call; a plan with edits answers no what-if variants
  (`what_if_skipped`). Each edit goes to its sport's sessions; `rest` without a sport rests every sport that day. A new
  preview of a stored plan (`plan_id` with no `overrides`) keeps the stored edits, refusing with `carried` the
  ones that no longer fit; given `overrides` replace them, and `overrides.dropped` lists the ones left out
  ([Overrides](training-plan.md#overrides)).
- `plan_get`: the stored plan, without Garmin: the one with `plan_id`, else the active plan, else the draft
  previewed most recently.

From 1.4.2 the descriptions of `plan_assess` and `plan_preview` are shorter (6,824 and 8,220 characters before,
4,539 and 6,976 after; `plan_preview` is 7,295 with plan writes on). They keep every argument and what applies to
a swim plan, the intake and critic roles' rules and
every scope and consent sentence; the longer how-to (the full list of what to ask, and how the server builds
plans of several sports, fitness plans and plans around calendar workouts) moved to the `plan-week`
[skill](skills.md), which the server serves with the plan tools.

### Training-plan writes

With `PLAN_WRITES=on` as well (it needs `PLAN_TOOLS=on`; full mode only), the server also has two tools that
change Garmin data, annotated as writes (`readOnlyHint` false), so a client can ask before it runs them:

- `plan_commit` (additive): puts the approved days of a `plan_preview` on your Garmin calendar, through the
  preview's commit token. The answer says `done`, `partial` (stopped early: call again after `retry_after_s`
  seconds), `unknown` (some changes may have landed: check `plan_get` first), `refused` or `declined` (you said
  no in the confirmation), with the days written, replaced and skipped as conflicts. On a red-flag day it does not
  write today's session (1.4.6, [Plan writes on a red-flag day](training-plan.md#plan-writes-on-a-red-flag-day)).
- `plan_cancel` (destructive): without a token, shows which future workouts of the plan it would delete and
  gives a cancel token; with the token, deletes them. Today's and past workouts, workouts linked to an activity
  and any workout the server did not write (a coach's, another app's) are kept.

For a multisport plan (1.2.0), `plan_commit`, `plan_apply_changes` and `plan_cancel` handle runs, rides, swims and
brick runs the same way. A day with two sessions is written swim first, then ride, then brick run. Only the sports
the plan schedules (`plan_sports`) are written. Another app's workout blocks a session only when it is the same
sport.

Both run only for a sign-in where you ticked "Also allow this app to change my Garmin calendar" on the consent
page (the `plan:write` scope; older sign-ins keep read access), never for the static bearer token. Where the
client supports it, the server asks you yes or no before each write; no answer within 3 minutes writes nothing.
Each description tells Claude to call them only after you approved the preview in the conversation. The switch, the token and the scope are listed in [SECURITY.md](../SECURITY.md#how-plan-writes-behave).
Neither name may go into `config/enabled-tools.txt` or `GARMIN_ENABLED_TOOLS`.

With plan tracking on too (`PLAN_TRACKING=on`, which needs `PLAN_TOOLS=on`), the server links finished
activities to the active plan's sessions (`plan_get` shows the links) and adds three tools. Only the switch adds
them: `config/enabled-tools.txt` and `GARMIN_ENABLED_TOOLS` cannot name them. None writes to Garmin
([Training plans: tracking](training-plan.md#tracking)).

- `log_feedback`: RPE (1-10), pain (0-10), a pain location from a fixed list and whether the pain is sharp,
  stored in the app's own database.
  - For one session of the plan, by its key; a later call changes only the values it gives.
  - Since 1.2.5, by `date` (yesterday or today) for a session that is not the plan's (a coach's workout,
    another calendar workout, an unplanned session): it needs no plan, keeps one record per day, and `clear`
    removes it ([Feedback by date](training-plan.md#feedback-by-date)). Pain of 4 or more, or sharp, caps that
    day's and the next day's `get_daily_status` advice ([rules version 4](daily-status.md#rules-version-4)).
  - From 1.4.4, when a call reports sharp pain, the answer's `note` tells Claude to say the red-flag sentence (a
    doctor's check before any training) again in its closing message. `log_checkin` does the same, also for `chest_fever_aches`. From 1.4.5
    both hold until that day ends: a later call that day, with `pain` 0 or milder or no symptoms too, gets the
    sentence and says which of the two was logged, and so does today's `get_daily_status` (`red_flag_note`; when the
    server could not check it, `unchecked_note`).
  - From 1.4.6 the descriptions of both tools say that a sharp or worsening pain you ask to log, or tell Claude when it asks
    about pain, is stored in that same turn, as you told it, after the red-flag sentence and without a read-back or a yes first.
    Pain you only mention is not stored. "It's gone now" or "make it 0" is a correction, and the red flag holds for the day;
    `clear` is for an entry made by mistake, and it lifts the red flag that entry, or a refused call for that date, left; the answer
    says when one still holds. A sharp pain with no effort number goes to
    `log_checkin` at once when that tool is on, then Claude asks for the effort. A call
    of either tool that fails says "Nothing was stored.", with the sentence when it reported sharp pain or
    `chest_fever_aches`. An "Internal server error" does not say it, since that call may have stored the record.
  - With `ACTIVITY_FEEDBACK=on` too (from 1.4.0, off by default), by Garmin `activity_id`: one record per
    activity with `rpe` and, for a swim, `equipment` and `lengths_override` from fixed lists, read back to you
    before it is stored, and `srpe` (RPE times moving minutes) in the answer. It never changes the daily advice
    ([Feedback per activity](training-plan.md#feedback-per-activity)).
  - Annotated idempotent, local-only and destructive (`clear` removes a record), never read-only; the server's
    instructions say it writes only this server's database instead of "No tool changes any data."
- `plan_activate`: tracking follows the active plan only. `start` follows a stored draft at the `version` you
  approved (on the active plan it adopts a newer version: a `plan_preview` of the active plan is only a proposal
  until you agree); `stop` makes the active plan a draft again, refused while the plan has workouts on the
  Garmin calendar. It never calls Garmin, writes only the app's own database, and is annotated additive,
  idempotent and local-only; its description tells Claude to call it only after you agreed. With
  `PLAN_WRITES=on`, `plan_commit` also starts a plan.
- `plan_review_week`: the weekly review. It reads the week from Garmin and the plan database and proposes
  changes for the next week by fixed rules that only hold or reduce load, each with a reason and its evidence.
  Each sport is reviewed in its own unit: runs in km, rides in minutes (indoor and virtual rides count),
  swims in metres (pool and open water); a plan with rides or
  swims answers `sports` and `metrics.by_sport`, and each change names its `sport`
  ([in every sport](training-plan.md#weekly-review-and-what-if-in-every-sport)). It is annotated read-only: it
  stores its proposals in the app's own database only, as it does the links.
  - A proposal changes nothing until you approve it: `plan_preview` with `accept_changes` patches the stored
    version into a proposed one that `plan_activate` starts once you agree (a second accept builds on the first:
    `changes.carried`).
  - With `PLAN_WRITES=on` too, `plan_apply_changes` (destructive, idempotent; the `plan:write` scope, as
    `plan_commit`) writes that version's workouts with the review's apply token
    ([Training plans: weekly review](training-plan.md#weekly-review)).

### Morning check-in

With `CHECKIN=on` (from 1.3.0; off by default), the server also has two tools, in full and key mode. The
switch, `CHECKIN` (`on` or `off`), is read by the app only. It needs a Postgres database (`DATABASE_URL`) and an
image built with `HISTORY=1`, and nothing else: no `HISTORY_SEARCH`, no worker, no plan switch. The app creates
the table itself at startup ([History search: check-ins](history-search.md#check-ins)).

To turn it on:

- **Railway**: add a Postgres service, then on the app set `HISTORY=1`, `DATABASE_URL` (the reference
  `${{Postgres.DATABASE_URL}}`) and `CHECKIN=on` ([Settings](deploy-railway.md#settings)). pgvector, the
  worker and the cron service are not needed.
- **Docker**: the only database there comes with history search. Turn history search on, then add
  `CHECKIN=on` to `.env` ([History search and training plans](deploy-docker.md#history-search-and-training-plans)).
- Render, Fly.io and Coolify: their templates have no Postgres database, so the check-in is not set up there.
- **A local install** (Claude Desktop or Claude Code start the server over stdio): set `LOCAL_DB=on` and
  `CHECKIN=on`, or tick the bundle's **Keep plans, check-ins and analyses on this computer**; the check-ins are
  kept in a SQLite file ([Local database](local-database.md)).

Cost: on Railway the Postgres service is about $3-5 a month ([History worker: Cost](history-worker.md#cost)).
With history search already on, the check-in uses its database and costs nothing more.

- `log_checkin` stores this morning's check-in in the app's own database, never Garmin.
  - Fields: `feel` (1-5, 5 best), `legs` (`fresh`, `normal`, `heavy`, `sore`), `symptoms` (`none`,
    `nose_throat` for nose and throat only, `chest_fever_aches` for a chest cold, cough, fever, body
    aches or unusual tiredness), `pain` (0-10) with `pain_location` (the list `log_feedback` uses) and `sharp`. A pain above 0
    needs its location and sharp (given now or stored before); the server never guesses them. The answer
    has the `caps` the record sets for that day's `get_daily_status` (`rest`, `no_hard`, `shorten`, the
    names its `caps` uses; only `rest` once a [red flag](daily-status.md#a-red-flag-day) was logged for that date) and
    `read_back_en`, one line to read back.
  - Corrections: `date` is empty for today or yesterday's date for a correction. A second call for the
    same day changes only the fields it gives: the answer lists `changed`, `kept` and `not_answered`.
  - Clearing: `clear` with a date removes that day's check-in, `clear_all` every check-in. It is for an entry made by
    mistake: it also lifts the red flag this tool logged, and the answer says when one still holds. A pain that is gone is a
    correction (`pain` 0).

  Its description tells Claude to read the fields back and store only after your yes; a sharp or worsening pain you ask to
  log, or tell Claude when it asks about pain, is stored at once instead (1.4.6), though an app with forms still shows the form. From 1.4.2, when the
  app Claude runs in shows forms (it declares form elicitation on that call), the server also asks you in a
  form before it stores or removes anything: the form lists the date and the fields as numbers and fixed words,
  and only **Store it** (or **Remove it**, **Remove all**) goes ahead, for the date the form showed (a form
  answered after midnight still stores that date). Any other answer stores nothing: the answer says `stored`
  false (or `cleared` false) with `approved` false and a note. The note tells two cases apart: you chose not to
  store (Claude does not ask again), or the form got no answer (it timed out after 1 minute, was dismissed or
  could not be shown; Claude asks you before it tries again). The wait is 1 minute, not the plan writes' 3, so
  it ends before the app gives up on the call. Every check comes before the form: a database that does not
  answer, another Garmin account, or a pain without its location and sharp gets its answer without a form. When
  the call changes any part of the pain, the form shows the whole pain as it will be stored. An app without forms gets no form, as before; which
  apps show one is in the [Claude surface check](claude-surface-check.md#d-does-a-confirmation-form-render-for-this-custom-connector).
  `log_feedback` has no form.

  **`CHECKIN_FORM`** (app only; `on` by default, or `off`): with `off` the server never shows the form, and
  `log_checkin` always works as for an app without forms (the read-back, then your yes in the chat). Use it when
  an app says it shows forms but cannot show this one (a scheduled routine, a headless run), so every call comes
  back with no answer. Any other value stops the start with `CHECKIN_FORM must be on or off (the default is on)`. Claude sends chest
  pain, fainting, palpitations or shortness of breath at rest to a doctor first, with the referral sentence
  word for word and no cause named, and stores nothing the athlete did not give. Sharp or worsening pain the
  athlete reports while checking in gets the referral sentence first too (1.4.1); pain logged earlier gets
  `get_daily_status`'s pain cap advice instead. Annotated destructive, idempotent and local-only, never read-only; the server's
  instructions say "No tool changes Garmin data" and what it writes.
- `get_checkins` (read-only) lists your check-ins of the last `days` (1-90, default 14), newest first,
  from the app's database; to know which account is signed in it reads your Garmin profile at most once
  every 6 hours (`get_stats`), and that read can fail like any Garmin call.
- `get_weekly_status` then also has the week's check-ins, `checkins` ([Weekly status](weekly-status.md#morning-check-ins)).

Check-ins are kept 90 days. Neither name may go into `config/enabled-tools.txt`, and `GARMIN_ENABLED_TOOLS`
cannot name `log_checkin` (it may leave `get_checkins` out). The rules are in
[SECURITY.md](../SECURITY.md#how-the-check-in-behaves).

### Stored activity analyses

With `ANALYSIS_STORE=on` (from 1.4.0; off by default) the server keeps `analyze_activity`'s results in the app's
own database, never Garmin, and has one more read-only tool, `get_metric_trend`, in full and key mode. The switch
needs `DATABASE_URL` and an image built with `HISTORY=1` (a local install: `LOCAL_DB`,
[Local database](local-database.md)). Set it on the app (the tool, and storing each
`analyze_activity` answer) and, with history search on, on the worker and the scheduler too: the worker then
analyses and stores the last 6 months, paced ([History worker: stored activity
analyses](history-worker.md#stored-activity-analyses)). With the switch off nothing is stored, `analyze_activity`
answers exactly as before and `get_metric_trend` is not listed.

What is stored: one row per account, activity and rules version, with the result's numbers and code words and a
compact numeric extract per lap and pool length (numbers and fixed words, never a name, note or description;
[Analyze one activity: stored analyses](analyze-activity.md#stored-analyses)). When `analyze_activity`'s rules
version changes, the worker re-derives every result from its extract without calling Garmin (with no worker, the
app does it at each start). A live call in which
the calendar, the planned workout, a ride's FTP or the feedback store failed keeps an analysis already stored under
the same rules (it would lose the targets or the declared lengths); with none stored it is stored. With the store on,
the server's instructions say that `analyze_activity` keeps its numbers in this server's database, and route
the trends of these session metrics (not HRV, VO2max, load or sleep) to `get_metric_trend`.
Rows are kept as long as the history (`history_extract.RETENTION_DAYS`, 392 days) and deleted at
each app start, on each write and read, and by the worker's daily sweep; an activity dated past that is never
stored, and `HISTORY_FORGET=yes` drops them. An activity Garmin names another owner for (someone else's public or
shared activity) is not stored, and `log_feedback` with `activity_id` and `clear` deletes that activity's rows when it removed a feedback
record, since an extract may hold the declared lengths and equipment.

From 1.4.8 the switch also keeps the numbers of the planned workouts the server reads (`history.workout_copies`), so
`analyze_activity` still has the targets after Garmin drops a finished workout from the calendar
([Analyze one activity: the rules](analyze-activity.md#analysis-rules-v3)). They are kept as long as the analyses.

#### get_metric_trend

`get_metric_trend(metric, sport, start_date, end_date, filter)` reads only stored analyses: it never calls Garmin
for data (one guarded call may find the account, as for the check-ins) and never analyses again. A series holds
one rules version only, and the swim and set numbers are `analyze_activity`'s own (the same functions), so a
session's value is the number that tool gives for it. A session stored under another rules version, or without a
value for the metric, is listed in
`missing` with its reason (`older_rules_not_rederived_yet`, `not_steady`, `not_long`, `no_normal_lengths`, ...;
`not_computed` when the stored row gives no reason the server knows). Each row also keeps the metrics version it
was computed with (3 from 1.4.1: best efforts with the recoveries in their place, stepless interval laps that make
up all the work as one block); after a new one the worker's daily sweep re-derives every stored row from its
extract without calling Garmin, 200 rows a job, and until then the row is listed as
`older_rules_not_rederived_yet`. With no worker (history search off, or a [local database](local-database.md)),
the app re-derives them itself in the background at each start, up to 5,000 rows a start, also without calling
Garmin. Calling `analyze_activity` for a session stores it again under the current versions at once. An ascent of 0 m counts as flat only in analyses stored from 1.4.1 on (an older
extract kept it as unknown).

| `metric` | `sport` | `filter` | Definition |
|---|---|---|---|
| `swim_strokes_per_25m` | swim | a stroke or empty | `analyze_activity`'s median strokes per 25 m of the normal lengths (`swim.normal`: no fins, drill, kick, rest or length-error lengths; the athlete's declared classes when logged); a stroke: the same over that stroke's normal lengths |
| `swim_seconds_per_25m` | swim | a stroke or empty | `analyze_activity`'s median seconds per 25 m of the normal lengths, as above |
| `ef` | run, bike | empty | efficiency factor: bike normalized power / average HR, run average speed (m/min) / average HR; steady sessions only (20 min or more, no rest or recovery laps, no interval laps of more than one planned step, so a workout of one work step counts, interval laps with no planned step only when they make up all the work in one run, as the worker stores a one-step workout or Garmin marks the laps of a plain run, no set whose reps have other laps between them, such as a Zwift workout with a lap per block and no linked workout, and `get_weekly_status`'s steadiness rule, where an ascent of 0 m counts as flat) |
| `decoupling` | run, bike | empty | lap-based aerobic decoupling (Friel, Pw:Hr and Pa:Hr; lap averages, not per-second data): (EF of the second half - EF of the first half) / EF of the first half x 100, halves by timer time, a lap across the middle split pro rata; negative = heart rate rose relative to output, the sign `get_weekly_status` uses (Friel writes it positive); sessions of 60 min or more only |
| `interval_compliance` | run, bike | empty | `analyze_activity`'s sets: each set's % of target as its answer gives it (the set's mean over the middle of its target range), averaged over the session's sets with a target, weighted by their reps; sessions with a linked planned workout; a ride at another FTP is left out as `targets_scaled` (1.4.8) |
| `best_effort` | run, bike, swim | the effort | lap-based: the best average over whole consecutive laps in their real order (rest and recovery laps stay in, so reps are never joined across a recovery; every window long enough is tried) lasting at least the effort's time (bike `power_1min`, `power_5min`, `power_20min`: W) or covering its distance (run `pace_1km`, `pace_5km`, `pace_10km`, swim `pace_100m`, `pace_400m`: seconds for that distance); not per-second data. Swims count only normal lengths in a row within one lap, as `analyze_activity`'s `best_s` does (the same 100 m number); a swim without a normal length is `no_normal_lengths` |

The answer: `series` (`date`, `value`, `activity_id`), `n`, `slope_per_week`, `change` and `change_pct` (a
least-squares line over the dates: its slope per week, its change from the first date to the last in the metric's
unit, and that change as a % of its value on the first date; null below 2 sessions), `better`, `date_range` (asked
and found), `unit`, `rules_version`, `definition` and `missing` (at most 60, then `missing_more`). `decoupling` is
a % near 0, so its `change_pct` is always null: its `change` is in percentage points. `better` says which way
reads as better: `lower` for the swim metrics and a best time (`pace_*`), `higher` for `ef` and a best power
(`power_*`), `closer_to_0` for `decoupling` (either sign is a change between the halves) and `closer_to_100` for
`interval_compliance` (100 is the middle of the targets; above it is not better). From 1.4.5 a series of fewer than 3
sessions, or with fewer than 7 days from the first to the last, also has `too_little_data` (`sessions`, `span_days`,
`min_sessions`, `min_span_days` and a fixed `note_en`): the numbers stay as described, but they are not a trend. Two
points always lie on a line, and a slope per week needs a week. The mark is absent on a longer series and on an empty
one. `end_date` may not be after today and the range is at most 366 days.

## What the server adds to upstream's answers

Upstream's answers are Garmin's data as JSON and are not this project's public API
([updates](updates.md)). Where they are easy to misread, the server adds fields (never removes or
renames one, and skips a field upstream already sends), corrects the record names below and ends the tool's description with a short
note (`TOOL_NOTES` and `ANSWER_ADDITIONS` in `ext/tool_answers.py`):

- `get_progress_summary_between_dates`: `unit`, Garmin's raw unit of `sum`, `avg`, `min` and `max`
  (`cm` for `distance` and `elevationGain`, `ms` for `duration` and `movingDuration`, `kcal` for
  `calories`), and per sport the same values converted: `sum_m` ... `max_m` (meters), `sum_s` ...
  `max_s` (seconds), or `sum_rounded` ... `max_rounded` (whole kcal).
- `get_training_status`, `get_training_load_trend`: `optimal_acute_load_min` and
  `optimal_acute_load_max`, the same values as `optimal_chronic_load_min/max`: the band is where
  acute load should sit, not a target for chronic load. Garmin's ratio (`load_ratio`, `acwr`) may be cut
  to one decimal; `get_daily_status` computes it to two.
- `get_lactate_threshold`: `running_threshold_power_watts`, the same value as
  `functional_threshold_power_watts` when Garmin's threshold power record is a running one (`sport`
  `RUNNING`): that is running power, not a cycling FTP (`get_cycling_ftp` has the FTP).
- `get_sleep_summary_range` (from 1.4.9): `averages`, the server's own averages of the nights: `range` (every night) and,
  for more than 7 days, `weeks` (7 days each, counted back from `end_date`, oldest first; the oldest may be shorter). Each
  has `start`, `end`, `avg_h`, `avg_hhmm`, `nights`, `nights_under_6h` and `avg_score`, by the weekly status's rule. A night
  with no sleep time is left out.
- `get_personal_record`: upstream's names for Garmin's record types are its own estimate, and some
  are wrong. The server corrects `record_type` and `value` by `type_id`: 10 is the best 20-minute
  power (watts, not a 100 km time), 20 the fastest 400 m pool swim, 22 the fastest 750 m (likely, and
  its `note` says so), 23 the fastest 1,000 m and 25 the fastest 1,500 m. For 19 and 21 the `note` says
  that the distance is not known. `raw_value` stays Garmin's own, and a name upstream has corrected
  itself is left alone.
- Description notes only: `get_activities` and `get_activities_by_date` say that the list and one `compare_periods` call
  are enough to review several workouts; `get_body_battery` event and `get_activity_splits` lap `start_time` are
  GMT; `get_activities` and `get_activities_by_date` `start_time` and `get_training_readiness`
  `timestamp` are local time; `get_vo2max_trend` returns one sport by default
  (running when the range has any running reading, else cycling; `sport` picks `running`, `cycling` or
  `both`), and the running VO2max is also `vo2_max` in `get_training_status`.
