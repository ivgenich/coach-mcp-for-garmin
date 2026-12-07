# Daily status

## What it returns

Ask "How am I today?" and Claude calls `get_daily_status` (the
[coach Project](../recipes/coach-project/README.md)'s instructions make it the first call).
The tool returns JSON with:

- `level`: `green`, `yellow`, `red`, or `incomplete` when neither sleep nor Training
  Readiness has synced yet; `recommendation` for today's planned workout.
- `level_reason` (1.3.0): which branch of the level rule decided, and the flags it counted, so
  an answer can explain the level without working it out again. See [level_reason](#level_reason).
- `recovery`: sleep (duration, score, stages), HRV beside its 7-day average and Garmin's
  status, resting HR beside its 7-day average, Training Readiness, recovery time, Body
  Battery, stress, SpO2, respiration.
- `load`: acute and chronic load, ACWR with Garmin's status, yesterday's sessions.
- `today` and `tomorrow`: planned workouts, each classed `hard_or_long` or easy and
  marked `completed` once done.
- `today_done`: the activities already recorded on that date, planned or not, oldest
  first: sport and Garmin's type, name, `start_local` (HH:MM), minutes, km, average and
  max heart rate, training `load`, aerobic and anaerobic training effect (`null` when
  Garmin has none). `null` when the activity search failed. No rule reads it; the report
  text shows it as one "Done today" line.
- `flags` (which rules fired) and `missing` (which values Garmin had none for).
- `in_range` (1.2.4): the ids of the rules that had every value they read and fired no flag, in
  the rules' order, so an answer can say what was checked and is fine. A rule with a missing
  value is in neither list (`load_spike` without Garmin's status is judged by the ratio, as when
  it fires), and `recovery_incomplete` is checked only on a hard or long day. No rule reads it.
- `plan`, only with plan tracking on (`PLAN_TRACKING=on`, see
  [Training plans](training-plan.md)): today's session of the stored training plan, or
  `null` without an active plan (a draft is never shown), outside its weeks, or when its database read failed. See "Training plan" below.
- `pain_cap`, only with plan tracking on and only when you logged pain of 4 or more, or sharp
  pain, for yesterday or today, for a plan session or (since rules version 4) by date: the pain
  behind the [pain cap](#pain-cap), its `source`, whether it changed the recommendation, and advice.

### Training plan

With plan tracking on, each full status first refreshes the plan's links: it matches the
plan's sessions against yesterday's and today's activities and today's and tomorrow's
calendar, the same way plan_get then shows them. An activity with only a GMT start time is
dated by the day Garmin listed it under, as everywhere else in the report. Two days of activities never cover a
session's whole window (the day before to the day after), so the daily status never settles
one as `missed` or `replaced`; the weekly status does. It then adds:

- `plan`: `workout_key`, `date`, `role` (easy, long, threshold and so on), `sport`,
  `planned_km`, `planned_min`, `link_status` (`done`, `done_early`, `done_late`, `partial`,
  `partial_early`, `partial_late`, `replaced`, `missed`, or `null` while it is not settled)
  `feedback_due` and `feedback_for`. On a plan day without a run, `role` is `rest` and the
  session fields are `null`. `feedback_for` is the `workout_key` of yesterday's or today's
  done or partly done session that has no feedback yet, and `feedback_due` is `true` when
  there is one: ask how it felt and store the answer with `log_feedback` for that key.
  In a multisport plan (a triathlon, or `plan_sports` with more than one sport) `sport` is `run`, `bike` or `swim`
  (a brick's run, key `-brick`, is a run), and a day can hold two sessions: `plan` is then
  the hard or long one, else the run, else the first. With a fitness plan (a plan with no race)
  whose block's last day is today or within 7 days, `plan` also has `block_ends`, one sentence
  ("The plan's block ends on 2028-02-20: plan_preview with its plan_id and the same arguments
  plans the next block."), and the text's plan line ends with it; no other plan has the field.
- `plans` lists every session of that day (`workout_key`, `role`, `sport`, `planned_km`,
  `planned_min`, `link_status`), each tracked against activities of its own sport (a ride
  includes indoor and virtual rides, a swim pool and open water). `plans` appears only on a
  day with more than one session; a running plan's answer has none. A day with one session has
  it in `plan` alone (the owner's app test looked for `plans` on such a day: that is by design).
- `today[i].plan` (`workout_key`, `role`) on each of today's calendar workouts that is the
  plan's own, of any sport.
- `plan_context` (1.2.4), on a day inside the plan's weeks: `week` of `weeks`, the week's
  `phase` and `week_kind` (as plan_get shows them), `races` (the A race and B races still
  ahead: `race` A or B, `date`, `days_to`, a B race's `kind`), a fitness plan's `block_end` and
  `days_to_block_end`, `last_pain` (the latest feedback with pain above 0 or sharp pain, on or
  before the day: `date` the session was done, `workout_key`, `pain`, `sharp`, and
  `progression_hold`, true at pain 4 or more or sharp pain, log_feedback's test) and `pain_cap`
  (whether the [pain cap](#pain-cap) applies today). It is read from the stored plan and its
  feedback and changes nothing: the same flags, level and recommendation come without it.

The report text adds one "Plan" line (with `plans`, each session in turn; a swim's distance in metres). The plan is read from the server's database, never
from Garmin, and it is best effort: when the database does not answer within 3 seconds, or
the Garmin answers carry no account id, the status comes without `plan`, exactly as with
plan tracking off. The plan feeds no flag and not the level. It changes the recommendation in
two cases. Since rules version 2, the day's sessions of the plan that are not on the Garmin
calendar (plan writes off, or not committed yet) count as today's planned workouts, hard or
long when the plan marks them so (its long and quality sessions), done once tracking linked
them, and `recommendation_plan` lists their `workout_key`s. A session whose Garmin workout is
on the calendar counts once, as that calendar workout. Before 1.2.0's app test a plan without
plan writes got `no_planned_workout` on its hard days. Since rules version 3, the
[pain cap](#pain-cap): pain you logged with `log_feedback` (since version 4 also pain logged by date, which
needs no plan). `plan`, `plan_context` and `pain_cap` are never
listed in `missing`. In key mode and in the probe there is no plan and no pain cap.

Garmin writes several Training Readiness readings a day. `recovery.readiness` (and its
level) is the morning one, taken at `readiness_at`; `recovery_hours` comes from the
newest reading, taken at `recovery_hours_at` (local HH:MM; for today it is counted down
to `generated_at`), because every workout resets it. When a later reading has another
score (after a workout, say), that score is `readiness_latest`, otherwise `null`.
`readiness_context` says which kind of reading the score is: `wake_up` normally; when
there is no wake-up reading (the watch was not worn overnight) the newest other reading is
used, `post_exercise` or `realtime`, and the report text says so ("Readiness after a
workout: 77"). The split is on purpose: `low_readiness` asks how well the night went, and
`recovery_incomplete` asks whether the latest workout is absorbed, so a morning workout is
not counted twice.
`body_battery` is the latest value of the day (for a past date, its last reading) and
`body_battery_wake` the value at wake-up; `stress_avg` is the whole-day average (so far,
for today).

Every number, flag, level and recommendation is computed on the server by the rules
below; Claude only phrases them. A value Garmin doesn't have is `null` and listed in
`missing`, never guessed, and a rule that needs it is skipped. `missing` covers every
`null` field of `recovery`, `load`, `today`, `today_done` and `tomorrow` (the fields the
report text prints first, then the rest in answer order), except the ones `null` by
design:

- `recovery.readiness_latest` (null whenever no later reading differs);
- `recovery.readiness_at` and `recovery.recovery_hours_at` while their value is null too
  (the value itself is listed);
- fields inside list items (a session's heart rate, a planned swim's minutes); a planned
  workout whose steps could not be read is listed as `today[0].structured`;
- `thresholds_athlete` values no planned workout needed (see "Hard or long"): `thresholds_read`
  lists the ones read from Garmin, so a null not listed there was not read;
- in key mode, the fields listed under "In key mode".

Arguments: `date`
(YYYY-MM-DD, default today in the time zone of the required service variable
`REPORT_TZ`; see [Settings](deploy-railway.md#settings)), `text_format` (`markdown` adds the
report text, in English), `probe` (only "have last night's sleep and Training Readiness
synced?", 2 Garmin calls) and `include_sources` (adds trimmed raw Garmin payloads and
their key paths, for debugging). A full status takes about a dozen Garmin calls, made in
parallel with per-call timeouts; a call that fails marks its values missing instead of
failing the status. The exception: when the first call fails because the Garmin login is
missing or expired, Garmin's rate limit, or the network (no other call is then made), the
tool answers with that error instead of a status. A rate limit on any later call still
starts the server's 15-minute call guard ([Troubleshooting](troubleshooting.md)). The calibration recipe then ends with
"calibration failed: no thresholds": fix the Garmin login and run it again.

## Daily status rules v4

Baselines are your own: Garmin's 7-day averages. The thresholds are starting values (see
"Calibration"); each status carries them under `thresholds`, and the lactate threshold
and FTP values the hard-workout rule used under `thresholds_athlete`, with `rules_version`.

| Flag | Fires when | Level |
|---|---|---|
| `low_hrv` | last night's HRV ≤ its 7-day average − 10 ms | yellow |
| `hrv_low_trend` | Garmin's 7-day HRV average below the low end of your balanced range on each of the last 3 days (needs all three) | red |
| `high_rhr` | resting HR ≥ its 7-day average + 5 bpm | yellow |
| `short_sleep` | under 6 h of sleep (not when `sleep_debt` fires) | yellow |
| `sleep_debt` | under 6 h last night and the night before | red |
| `low_readiness` | Training Readiness under 40 | yellow |
| `load_spike` | Garmin's ACWR status is HIGH or VERY_HIGH; with no status, ACWR > 1.5 | red |
| `load_rising` | ACWR > 1.3 while Garmin's status is not HIGH or VERY_HIGH (never together with `load_spike`) | yellow |
| `recovery_incomplete` | a hard or long workout still to do today and Garmin's recovery time is still ≥ 6 h | yellow |

Garmin's schedule has a date but no time of day, so "recovery time longer than the time
until the workout" is approximated by the 6 h rule.

**Level:** any red flag → red; otherwise sleep and readiness both missing → incomplete;
otherwise 3 or more yellow flags → red, 1–2 → yellow, none → green.

**Recommendation:** nothing planned today (on the calendar, or with plan tracking on in the
plan: see "Training plan") → `no_planned_workout`; everything planned today
already done → `done_today`; level incomplete → `no_recovery_data` (decide by feel);
otherwise, by the workouts still to do:

| Level | Yellow flags | A hard or long one left today | Only easy ones left |
|---|---|---|---|
| green | 0 | `as_planned` | `as_planned` |
| yellow | 1 | `as_planned_may_stop`: as planned, stop if it feels wrong | `as_planned` |
| yellow | 2 | `zone2_or_shorten`: make it Zone 2 or shorten it | `as_planned` |
| red | any | `short_zone2_or_rest`: short Zone 2, or rest | `shorten` |

With plan tracking on, logged pain can then cap the code: see [Pain cap](#pain-cap).

**Hard or long:** a workout is hard when its steps at intensity add up to at least 300 s
or 1000 m of work (`hard_min_work_s`, `hard_min_work_m`), so a few strides never make a
run hard. A step other than warm-up, cool-down, recovery or rest is at intensity when it
has:

- a heart rate, power or pace zone target of 4 or higher (primary or secondary target);
- a pace or speed range whose midpoint is at least 0.90 × your running lactate-threshold
  speed (`hard_pace_of_lt_speed`);
- a power range whose midpoint is at least 0.91 × your cycling FTP (`hard_power_of_ftp`);
- a heart rate range (bpm) whose midpoint is at least 0.95 × your lactate-threshold heart
  rate (`hard_hr_of_lthr`).

Without the threshold a range needs (and always for swim pace), a range counts only on an
interval step inside a repeat of 2 or more. A range alone proves little: workouts synced
from TrainingPeaks put pace ranges even on easy single-step runs. Your lactate threshold
and FTP are read from Garmin only when a workout needs them, so the others are `null` in
`thresholds_athlete` and not listed in `missing`. A step with an intensity target but no
zone and no values (Garmin's swim workouts often have a bare pace target) counts as
not at intensity; when no step qualifies and such steps exist, the reason reads
"intensity unknown: targets without values". A workout without steps
counts as hard when its name says so, in English (interval, tempo, threshold, VO2, race,
hard, brick, and since rules version 2 fartlek and progression). A name in another language
does not count. A workout with steps is judged by its steps only: a "fartlek" whose fast
parts add up to less than the minimum hard work is not hard. `plan_assess` and `plan_preview`
classify the calendar's workouts of the next 14 days with these same rules and steps. Phrases that say the opposite do
not count either: "pre-race" and "post-race", "race" in a shakeout's name, "not hard" or "no
hard", and a keyword with "-free" ("tempo-free"); any other keyword in the same name still
does ("Intervals with recovery jogs" is hard).

A workout is long when its estimated duration or distance reaches run 75 min / 15 km,
bike 150 min / 70 km, swim 75 min / 3.5 km, other sports 90 min. The duration is Garmin's
estimate when there is one; otherwise it is added up from the steps only when every step
is timed. A workout set by distance, like most swims, then has no duration, and only its
distance can make it long.

**Done:** a planned workout counts as done when Garmin linked an activity to it or, since
Garmin rarely does, when an activity of the same sport (run, bike, swim, other) was
recorded on the same local date; each activity completes one workout at most. Done
workouts drop out of the hard-day rules: the table's hard column and
`recovery_incomplete` look only at workouts still to do.

### Pain cap

New in rules v3 (1.2.1; v2 had the same flags, levels, thresholds and table, and no pain cap).
With plan tracking on, when you logged pain of 4 or more (0-10), or sharp pain, with
`log_feedback` for a session of the active plan that was planned or done yesterday or today (by
the report's date; a session done a day early or late counts on the day it was done too), or
(since [rules version 4](#rules-version-4)) by date for yesterday or today, the
recommendation must not be a hard session. When a hard or long session is still to do today, on
Garmin's calendar (as in the table; an unreadable calendar counts as hard) or the plan's own
session of today (role long, threshold, intervals, marathon pace or race, or one the plan marks
hard or long, not yet done or partly done), any code that allows more than Zone 2
(`as_planned`, `as_planned_may_stop`, `no_recovery_data`, `no_planned_workout`, `done_today`,
`shorten`) becomes `zone2_or_shorten`, or `short_zone2_or_rest` on a red day.
`zone2_or_shorten` and `short_zone2_or_rest` stay. With only easy sessions left the code stays:
an easy session is no hard session. Flags and level are never changed by the cap.

The 4 is the same number as `log_feedback`'s `progression_hold` and the weekly review's rule A6;
those keep working as before. A coach's workout on the calendar gets the capped recommendation, and the
server never changes a Garmin workout. `pain_cap` then says why: `source` (`plan_session`, or
`logged_by_date` since rules version 4), `workout_key`, `date`, `role` and `sport` of the session, its
`pain`, `pain_location` and `sharp` (of several sessions in the window, the highest pain, then sharp,
then the latest), `threshold` (4), `capped` (`true` when the cap changed the recommendation),
`recommendation_uncapped` (the table's code) and `advice_en` ("if it persists or is sharp, see a
physiotherapist or doctor"). The report text adds one "Pain" line. Without such feedback, with
plan tracking off, without an active plan and no pain logged by date, or when the plan's database does
not answer within 3 seconds, there is no `pain_cap` and the recommendation is the table's.

### Rules version 4

New in 1.2.5. The only change from version 3: the pain cap also reads the effort and pain that
`log_feedback` stored by date ([feedback by date](training-plan.md#feedback-by-date)), for a coach's
session (from TrainingPeaks, say), another calendar workout or an unplanned session. Flags, levels,
thresholds, the table and the cap's own rule are those of version 3.

- **Which records:** the records by date for the report's date or the day before (yesterday or today)
  with pain of 4 or more, or sharp pain: the same test as for a plan session. Of two, the higher pain,
  then sharp, then the later date. Pain 3 that is not sharp, or a record two days old, caps nothing.
- **No plan needed:** the lookup runs with plan tracking on whether or not a plan is active. Without a
  plan, `plan` is `null` as before, there is no `plan_context`, and only Garmin's calendar decides
  whether a hard or long session is still to do today. With an active plan, its own hard session of
  today counts too, as for plan feedback.
- **What it caps:** the same as version 3: a code that allows more than Zone 2 becomes
  `zone2_or_shorten` (`short_zone2_or_rest` on a red day) when a hard or long session is still to do
  today; with only easy sessions left, or none (a rest day), the code stays and `pain_cap` still says
  why (`capped` false). The day the pain was logged for may be a rest day: it still counts.
- **What `pain_cap` says:** `source` is `logged_by_date`; `workout_key`, `role` and `sport` are `null`
  (a record by date names no session); `date` is the day it was logged for. `advice_en` names no plan
  session: "Pain of 4 or more, or sharp pain, logged for yesterday or today: no hard session today,
  and tell the coach who sets the sessions. If it persists or is sharp, see a physiotherapist or
  doctor. Training guidance, not medical advice." The "Pain" line reads "Pain 5, knee, logged for
  2026-12-01: no hard session today; ...".
- **A plan session and a record by date at once:** one cap, never two. The stronger record sets it:
  the higher pain, then sharp, then the later date; on a tie the plan session's, which names the
  session. The recommendation is the same either way, since the cap has one result; only `pain_cap`'s
  fields differ. `plan_context.pain_cap` is true when either applies, and `plan_context.last_pain`
  still reads the plan's own feedback only.
- **Never the level or flags:** like version 3, the cap changes `recommendation` and
  `recommendation_en` only.
- **Without a record by date** every answer is version 3's, apart from `rules_version` (4) and
  `pain_cap.source` (`plan_session` when plan feedback set the cap). With plan tracking off there is
  no plan store, so nothing is read (`log_feedback` is served only with plan tracking on). Key mode and
  the probe have no pain cap. The lookup adds one read of the database, inside the same 3-second limit;
  when it fails, the plan feedback's cap still applies.

### level_reason

New in 1.3.0, on the full status (not the probe): `{"code": ..., "flags": [...]}`, from the same
function as the level, so the two never differ. It is an answer field only and changes no rule.

| `code` | Level | When | `flags` |
|---|---|---|---|
| `red_flag` | red | any red flag | the red flags' ids |
| `no_sleep_or_readiness` | incomplete | no red flag, and sleep and readiness both missing | `[]` |
| `three_yellow_flags` | red | 3 or more yellow flags | the yellow flags' ids |
| `yellow_flags` | yellow | 1 or 2 yellow flags | the yellow flags' ids |
| `no_flags` | green | no flag fired | `[]` |

A red flag wins over missing data, and missing data wins over yellow flags, as in the level rule. The
ids are in the order of the flag table above. `no_flags` with a short `in_range` means few rules could
run; `missing` says which values were absent.

## Calibration

The thresholds are general starting values. After about four weeks of reports, compare
the flags with how you actually felt: on the report page
([morning report recipe](../recipes/claude-ai-morning-report/README.md)), tap
good / ok / tired each morning. The one-time routine in
`recipes/claude-ai-morning-report/calibration.md` then counts how
often each flag fired on days you felt fine or tired, and proposes at most five one-step
threshold changes in the page's calibration tab (it needs at least 14 days with a feel
pick). It changes nothing itself. To apply a proposal, edit `THRESHOLDS` in
`ext/daily_status.py` (or `ext/weekly_status.py`), bump `RULES_VERSION`, run the tests and
deploy. A changed threshold changes the public API: see
[Updates and versions](updates.md#the-public-api).

## In key mode

With a Garmin Personal API key, Garmin shares no training readiness, training status or load,
and no planned workouts, so the daily status never asks for them. `recovery.readiness`,
`recovery.readiness_level`, `recovery.recovery_hours`, `load.acwr`, `load.acwr_status`,
`load.acwr_percent`, `load.acute`, `load.chronic`, `load.readiness_acute_load`, `today` and
`tomorrow` are always null. Those the report text shows (readiness, recovery time, ACWR and
its status, today, tomorrow) are listed in `missing`; `recovery.readiness_level`,
`load.acute`, `load.chronic`, `load.acwr_percent` and `load.readiness_acute_load` are not.
With
`include_sources` each skipped source reads
`skipped: not available with a Garmin Personal API key`. The rules `low_readiness`,
`load_spike`, `load_rising` and `recovery_incomplete` never fire; the HRV, resting heart rate
and sleep rules work as in `full` mode. Without the planned workout the status treats every day
as a hard one, the cautious reading: on yellow and red days you get the advice for a hard
workout, and `no_planned_workout` and `done_today` never come. With `probe`, `readiness_ready`
is `null` (not applicable): a routine of your own that waits for readiness must stop on `null`.
Every answer carries a `key_mode_note` field, and its markdown text ends with that note. The
rules and `RULES_VERSION` are the same in both modes (key mode has no plan, so no pain cap).

The morning report recipe stores these statuses on a private claude.ai page:
[recipes/claude-ai-morning-report/README.md](../recipes/claude-ai-morning-report/README.md).
