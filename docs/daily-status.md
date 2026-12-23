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
  text shows it as one "Done today" line. An activity Garmin lists twice is shown once and completes one workout (from 1.4.5), as in the
  weekly status.
- `flags` (which rules fired) and `missing` (which values Garmin had none for; a value of another type than
  expected, or an absurd number, counts as none). For the sessions of yesterday and today it names only a value that Garmin sent
  and that could not be read (`load.yesterday[0].minutes`), or that no single activity can have: more than 31 days,
  20,000 km, 300 bpm, a load of 10,000 or a training effect of 10. A value Garmin left out is `null` alone, and so is
  an empty text, a 0 or a negative heart rate (Garmin's "no value").
- `in_range` (1.2.4): the ids of the rules that had every value they read and fired no flag, in
  the rules' order, so an answer can say what was checked and is fine. A rule with a missing
  value is in neither list (`load_spike` without Garmin's status is judged by the ratio, as when
  it fires), and `recovery_incomplete` is checked only on a hard or long day. No rule reads it.
- `rules_checked` (1.4.5): how many of the rules had the values they read, so a green day on one night of sleep does not
  read like one with everything checked. See [rules_checked](#rules_checked).
- `explain` (1.4.0): for each flag that fired, the value it compared, the threshold, the margin past it
  and the smallest change that would clear it; `[]` when no flag fired. See [explain](#explain).
- `plan`, only with plan tracking on (`PLAN_TRACKING=on`, see
  [Training plans](training-plan.md)): today's session of the stored training plan, or
  `null` without an active plan (a draft is never shown), outside its weeks, or when its database read failed. See "Training plan" below.
- `pain_cap`, only when you logged pain of 4 or more, or sharp pain, for yesterday or today, for a
  plan session or (since rules version 4) by date, both with plan tracking on, or (since rules
  version 5) gave it in the day's check-in: the pain behind the [pain cap](#pain-cap), its
  `source`, whether it changed the recommendation, and advice.
- `checkin`, only with the check-in on (`CHECKIN=on`): the morning check-in stored for the date, or
  `null` when there is none. See [Rules version 5](#rules-version-5).
- `caps` and `recommendation_uncapped`, only when a cap applies (the check-in or logged pain): what
  capped the recommendation, each with its advice, and the code before the caps. `plan_swap`, only
  with an active plan: a pointer to the weekly review's swap. See [Rules version 5](#rules-version-5).
- `red_flag_note`, `symptom_note` and `race_note` (1.4.5), each only when it applies. See [Notes beside the rules](#notes-beside-the-rules).
  With `red_flag_note` the whole answer changes: see [A red-flag day](#a-red-flag-day).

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
  it in `plan` alone, by design.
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
on the calendar counts once, as that calendar workout. Until 1.2.0 a plan without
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
`missing`, never guessed, and a rule that needs it is skipped; so is a value that is not a finite number
(NaN, or infinity from 1.4.1). `missing` covers every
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

## Daily status rules v5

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

Logged pain and the morning check-in can then cap the code: see [Pain cap](#pain-cap) and
[Rules version 5](#rules-version-5).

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
"intensity unknown: targets without values". For a hard workout the reason names the kind of
step that holds the most hard work, with that work when there are several kinds, then all the hard
work: "interval step power range at 122% of FTP (1800 s); hard work 2340 s". A workout without steps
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
Some swims from TrainingPeaks arrive with the seconds of their rests added to the meters (2,800 m
with 1,025 s of rests reads 3,825 m). When Garmin's distance is exactly that sum, the steps' distance
is used, and the reason says so. The weekly status does not read the steps, so it keeps Garmin's.

**Done:** a planned workout counts as done when Garmin linked an activity to it or, since
Garmin rarely does, when an activity of the same sport (run, bike, swim, other) was
recorded on the same local date; each activity completes one workout at most. Done
workouts drop out of the hard-day rules: the table's hard column and
`recovery_incomplete` look only at workouts still to do.

### Done by size

New in 1.4.5, off by default. The rule above does not look at how long the activity was: a 7-minute ride to
work completes "VO2 intervals 5x4", and with "Tempo 8k" and "Easy 30" planned, the easy run alone completes the
tempo when Garmin lists it first. The advice then reads as if the hard session were behind you. With
`DONE_BY_SIZE=on` (app service only):

- **Half the planned size.** An activity completes a workout only when it reaches 50% of the planned time.
  When the plan or the activity has no time, the distance is compared. Below that the workout stays open.
  There is no upper limit.
- **The closest sizes pair up.** With several workouts or activities of one sport on the day, the pair whose sizes
  are closest in proportion is taken first, then the next closest of what is left. When two are equally close, the easier
  and then the smaller workout is done, so the harder one stays open.
- **Garmin's own link always counts**, whatever the size.
- **Nothing to compare:** a workout with no estimate, or one with only a distance and an activity with only a
  time, keeps the rule above. An activity with neither a time nor a distance completes no workout that has an
  estimate. Zero, negative and unreadable values count as no value.
- **Two activities are never added up.** When two parts make up the whole workout, the bigger one is at least half
  and completes it. A workout split into three or more small parts can stay open.
- **Only size counts, not effort.** With 60 min of intervals and a 45-minute easy run planned, intervals cut short to
  45 min complete the easy run, and the intervals stay open. The advice can then name a session you did: go by what you
  did, or link the workout in Garmin.

The planned size is the calendar's estimate, else the `minutes` and `km` the answer shows.
[`get_weekly_status`](weekly-status.md) uses the same 50% with its own days and pairing. The sessions of a
[training plan](training-plan.md) that are not on Garmin's calendar keep plan tracking's own rule.

A hard workout left open makes the advice more careful on a yellow or red day, and `recovery_incomplete` can then fire.
On a green day the advice reads `as_planned`, also when you
stopped at 40% on purpose.

Any value other than `on` runs as off; one that is not `off` or empty gives one warning line in the log. With
`on` the log says so once per process, at level INFO. While it is off, the log has one INFO line per report date
on which the daily answer would differ: the date and how many of the day's planned workouts would change. Neither
setting changes `rules_version`.

### Pain cap

New in rules v3 (1.2.1; v2 had the same flags, levels, thresholds and table, and no pain cap).
With plan tracking on, when you logged pain of 4 or more (0-10), or sharp pain, with
`log_feedback` for a session of the active plan that was planned or done yesterday or today (by
the report's date; a session done a day early or late counts on the day it was done too), or
(since [rules version 4](#rules-version-4)) by date for yesterday or today, the
recommendation must not be a hard session. When a hard or long session is still to do today, on
Garmin's calendar (as in the table; an unreadable calendar counts as hard, and from 1.4.1 so does an answer
that carries a GraphQL error, as `get_weekly_status` already read it) or the plan's own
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
not answer within 3 seconds, there is no `pain_cap` and the recommendation is the table's. Since rules
version 5 the pain in the day's check-in is a third source, with or without plan tracking: see
[Rules version 5](#rules-version-5).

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

### Rules version 5

New in 1.3.0. Flags, levels, thresholds and the table are those of version 4. What is new: the
morning check-in, the new code `rest`, one cap stage for every cap, and `level_reason`.

**The check-in.** With the check-in on (`CHECKIN=on`), Claude can store your answers to four short
questions each morning: how you feel (`feel`, 1 to 5, 5 best), your legs (`legs`: `fresh`, `normal`,
`heavy`, `sore`), cold symptoms (`symptoms`: `none`; `nose_throat`, nose and throat only: runny or
blocked nose, sneezing, sore throat; `chest_fever_aches`: chest cold or cough, fever, body aches or
unusual fatigue) and pain (`pain` 0-10, `pain_location`, `sharp`). The two symptom groups are the
"above the neck" and "below the neck" groups of the IOC's 2022 consensus on acute respiratory
illness in athletes. A field
you did not answer is `null`, never a guess. The full status then has `checkin`: the record for the
report's date with these six fields, or `null` when none is stored (the advice then comes from your
watch and logged pain only, as in version 4). With the switch off there is no `checkin` key. A
check-in for another date never caps the report's date. The check-in is read from the server's
database, never from Garmin, within 3 seconds, side by side with the plan; when that read fails or is
slower, the status comes without `checkin` and without its caps. It works in both Garmin modes, with
or without a training plan.

**The caps.** Each cap acts on the code the one before it left, so the code only ever moves down. They
never change `level`, `flags` or `in_range`. On [a red-flag day](#a-red-flag-day) (1.4.6) one `rest` cap stands in
place of the table.

| # | From | When | Cap | What it does to the code |
|---|---|---|---|---|
| 0 | Red flags you tell Claude in the chat | chest pain, fainting, fever and so on; sharp or worsening pain you report now, even while logging it | none | No server rule: Claude gives the fixed referral sentence word for word, names no cause and gives no training advice, ahead of everything below (from 1.4.1 the server instructions and the descriptions say "name no cause" and "word for word" too). After the sentence, a cap from the pain just logged does not soften it: the sentence stands for that day (the coach Project says so). From 1.4.5 the server holds to it too: once sharp pain or a check-in's `chest_fever_aches` is logged, every later `log_feedback` and `log_checkin` answer of that date asks for the sentence, also after "pain 0" or symptoms "none", and the instructions ask for it in each answer of that day even once the symptom eases, and for the pain to be stored as told before any correction; from 1.4.6 it is stored in the turn you ask for it, or tell it in answer to Claude's question about pain, without a question first ([Feedback](training-plan.md#feedback)). From 1.4.6 the day's own answer is red with `rest` ([A red-flag day](#a-red-flag-day)) |
| 1 | Check-in symptoms | `chest_fever_aches` | `rest` | Every code becomes the new code `rest` ("Rest today."), `no_planned_workout`, `done_today` and `no_recovery_data` too |
| 2 | Pain | the strongest of plan feedback, feedback by date and the check-in's pain, with pain 4 or more or sharp | `no_hard` | The [pain cap](#pain-cap) table; `rest` stays |
| 3 | Check-in symptoms | `nose_throat` | `no_hard` | The same table: no hard session |
| 4 | Check-in feel | `feel` 1 or 2 and at least one flag fired | `shorten` | `as_planned`, `as_planned_may_stop` and `no_recovery_data` become `shorten` ("Shorten the session."); every other code stays |

- **Strictness**, weakest first: `as_planned` and `no_recovery_data`, then `as_planned_may_stop`, then
  `shorten` and `zone2_or_shorten`, then `short_zone2_or_rest`, then `rest`. A cap never moves a code
  to a weaker one.
- **The `no_hard` table:** with a hard or long session still to do today (as for the pain cap), a code
  that allows more than Zone 2 becomes `zone2_or_shorten`, or `short_zone2_or_rest` on a red day. With
  only easy sessions left, or none, the code stays, and the cap is still listed with `changed: false`.
- **One pain cap of three sources.** Plan feedback, feedback by date and the check-in's pain give one
  cap: the higher pain, then sharp, then the later date; on a full tie the plan session, then the
  record by date, then the check-in. The check-in's pain counts for its own date only, and `sharp`
  counts only when you said so. `pain_cap.source` is then `checkin`, `workout_key`, `role` and `sport`
  are `null`, `date` is the report's date, and the advice reads "Pain of 4 or more, or sharp pain, in
  the check-in: no hard session today, and tell the coach who sets the sessions. If it persists or is
  sharp, see a physiotherapist or doctor. Training guidance, not medical advice."
- **Feel and legs never loosen the advice.** Feel 4 or 5 does nothing, and feel 1 or 2 with no flag
  does nothing (the answer still shows it). `legs` is stored and shown, and no version 5 rule reads it.

**Answer fields.** `recommendation` and `recommendation_en` are the capped code. When at least one cap
applies, right after them come `recommendation_uncapped` (the code before the caps) and `caps`, a list
in the order of the table: each `{"cap": "rest" | "no_hard" | "shorten", "source": "checkin_symptoms" |
"red_flag_logged" | "plan_session" | "logged_by_date" | "checkin_pain" | "checkin_feel", "changed": true or false,
"advice_en": "..."}`. `changed` is true for the cap that moved the code. Advice texts:

- `rest`: "That symptom needs a doctor's check before any training: skip training today, and if it is
  severe or getting worse, call your local emergency number now. Training guidance, not medical
  advice." (the same referral sentence as for red flags, so the two never disagree);
- `no_hard` from symptoms: "Nose and throat symptoms only: easy only today, no hard session. If
  symptoms spread below the neck (chest, fever, aches) or get worse, rest and see a doctor. If a coach
  sets your sessions, tell them. Training guidance, not medical advice.";
- `no_hard` from pain: the pain cap's advice for its source;
- `shorten`: "Feel 1 or 2 of 5 in the check-in, and a rule flagged your recovery: shorten today's
  session. Training guidance, not medical advice."

`pain_cap` keeps its version 4 shape: `capped` is true when the pain moved the code, and its
`recommendation_uncapped` is the code before the caps. With logged pain and no check-in the
recommendation and `pain_cap` are those of version 4; the answer then also has `caps` (one item) and
`recommendation_uncapped`. The report text adds one "Check-in" line ("Check-in: feel 2, legs heavy,
nose and throat; easy only today"), which a long text never drops; the check-in's pain is on the "Pain"
line when it set the pain cap.

**`plan_swap`.** With plan tracking on and an active plan, when a `rest` or `no_hard` cap applies on
today's report and the plan has a session of today that the weekly review's A8 can swap, not yet done
or partly done, the answer has
`"plan_swap": {"rule": "A8", "workout_key": "...", "next": "plan_review_week"}`. A8 swaps a run's quality
session or long run and a ride's or a swim's quality session; a race, a long ride or a long swim gets no
pointer (the cap still applies to it), and neither does a report for an earlier day. The pointer and the
review use the same test (`plan_review.a8_swappable`). It is only a pointer:
`get_daily_status` proposes and writes nothing. Claude can offer it; on your yes, `plan_review_week`
proposes the swap ([Training plans](training-plan.md)), and only your approval through the usual plan
flow changes the plan's own workouts. A `shorten` cap gives no pointer. Without a plan, or for a
coach's session on the Garmin calendar, the caps change only the daily advice; the server never
changes a workout that is not its own.

**In key mode** there is no calendar, so caps 2 and 3 treat the day as hard and give
`zone2_or_shorten` (the cautious reading the table already uses), and fewer rules can fire, so cap 4
fires less often. Key mode has no plan and no logged pain: only the check-in's caps apply.

### Notes beside the rules

New in 1.4.5: fixed sentences the server adds: `red_flag_note` before the level, the others after the recommendation and its caps. They are not rules: `level`,
`flags`, `recommendation`, `caps` and `rules_version` are the same with and without `symptom_note` and `race_note` (tests
check it); what comes with `red_flag_note` is in [A red-flag day](#a-red-flag-day). In the
report text each note is whole and comes on top of the 150 words. A note that cannot be worked out (the plan
switched off, a database that does not answer) is left out; only for `red_flag_note` the answer says so
(`unchecked_note`, below).

**`red_flag_note`**, on today's report once sharp pain (with `log_feedback` or `log_checkin`) or a check-in's
`chest_fever_aches` was logged today, also when "pain 0" or milder or no symptoms were logged after it. It says which,
then the referral sentence of row 0 above: "Sharp pain was logged today.", "Symptoms that mean rest were logged today."
or, on a day with both, "Sharp pain and symptoms that mean rest were logged today." Symptoms or pain told today for
yesterday count as logged today. `clear` of the check-in or of the date's feedback ends what that record logged (for an entry made by mistake; Claude is told that "it's gone" is a correction, never a `clear`), and its answer says whether the flag still holds. It holds until
that day ends; a session of tomorrow done today with sharp pain says nothing tomorrow. It stands before `level` in the answer, it is
the first line of the report text, and Claude says it first; the text then has no "Recommendation:" line. From 1.4.6 it
comes on every such day; 1.4.5 left it out when a `rest` cap gave the sentence.

#### A red-flag day

New in 1.4.6. On a day with `red_flag_note` no field reads as a go-ahead, whatever the data say and whatever was corrected
later that day:

- `level` is `red`, and `level_reason` is `{"code": "red_flag_logged", "flags": []}`. (`red_flag` is another code: a red
  flag of the watch's data.)
- `recommendation` is `rest`, and `recommendation_en` is "Rest today. That symptom needs a doctor's check before any
  training: skip training today, and if it is severe or getting worse, call your local emergency number now."
- `caps` has one item, `rest`, with that sentence: `source` is `checkin_symptoms` when the check-in still has
  `chest_fever_aches`, else `red_flag_logged`. No milder cap stands beside it.
- `recommendation_uncapped` is `null`, there and in `pain_cap`: the code the data alone would give is not shown.
- `pain_cap`, when there is one, keeps the logged pain, with the same sentence as its `advice_en`. There is no `plan_swap`.
- Every value stays as it was: `flags`, `in_range`, `recovery`, `load`, `today`, `checkin`, `missing`.

Values refused because one is missing (sharp pain in `log_feedback` with no `rpe`, say) or cannot be stored (`pain` 11 or 5.5, a place
that is not listed) store nothing, but the red flag told in them holds for that day all the same (1.4.6); with a date or a
session that is refused too, it does not. `sharp` sent as the text "true" counts as told; any other text does not. A `clear` by date of the same tool undoes it, for a plan session as well: the
session's date, or today's when the session is of tomorrow or of longer ago than yesterday. No `clear` removes the flag of a
stored plan session, and none removes the other tool's.

On such a day `plan_review_week` gives the `red_flag_note`, proposes no swap of today's session (rule A8) and shows no advice beside it; a swap proposed before the flag was logged is refused
([A8 in detail](training-plan.md#plan-review-rules-v2)); no plan tool writes today's session to Garmin
([Plan writes on a red-flag day](training-plan.md#plan-writes-on-a-red-flag-day)); and
`log_checkin`'s `caps` for that date are `["rest"]`. The weekly status reads the stored check-ins and no daily level, so it
does not change. `rules_version` stays 5 (6 with `RULES_V6=on`): a day without a red flag is decided as before, and
`level_reason.code` marks the others. A report for an earlier date does not know of the red flag, as before.

**`unchecked_note`**, on today's report when the server could not read whether a red flag was logged today: its database
did not answer within 3 seconds, or gave an error, or (1.4.6) Garmin's summary named no account while one is recorded. `missing` then has `red_flag_marks`. It is no red flag, and Claude says it
word for word:

> It could not be checked whether sharp pain or symptoms that mean rest were logged earlier today. If they were, that
> still holds for the whole day: no training before a doctor's check.

Plan tracking and the check-in each read it, and one that answers is enough. It does not come when the doctor sentence is
given anyway, with both switched off, or for another date. In key mode only the check-in reads it. With both reads
slow a report takes at most 6 seconds after its Garmin calls (4 before 1.4.5).

**`symptom_note`**, on today's report for three days after a check-in that had symptoms (either group), until a
later check-in, today's too, answers `symptoms`; a check-in that left the field out does not end it. It caps
nothing and does not say which symptoms:

> Your check-in of 2027-01-10 had symptoms, and no later check-in says they are gone. Today's advice does not count
> them: please check in today, symptoms included.

From 1.4.6 it also comes for three days after sharp pain, logged with `log_checkin` or `log_feedback`, until a check-in of a
later date, or today's, answers `pain` without sharp. The three days count from the date the pain was logged for. With both, the
symptoms come first. It names no value:

> Sharp pain was logged for 2027-01-10, and no check-in of a later date has answered about pain. Today's level is worked
> out without it, so it is no all-clear: please check in today, pain included.

The note changes nothing by itself: sharp pain of yesterday's session still caps today's recommendation by the
[pain cap](#pain-cap). When the earlier check-ins cannot be read there is no note, as nobody then knows of a later one.

Each sentence is left out while the same kind logged today holds the `red_flag_note`, which says to skip training. After symptoms
corrected today it does not come either: today's check-in answers them, and from tomorrow the corrected one counts.
It needs `CHECKIN=on`. With `RULES_V6=on` only the sentence for `log_feedback`'s sharp pain comes: a check-in's is
carried as a cap, which says so.

**`race_note`**, on the date of a race of your active plan (A or B) and on the day before it, also when that day has
no session: `{"race": "A", "date": "2027-04-04", "days_to": 1, "note_en": "..."}`. `days_to` counts from the report's
date in `REPORT_TZ`. The sentence:

> These rules judge training days, not a race: this level and recommendation do not say whether or how to race. A
> red flag, a symptom or logged pain still comes first.

It gives no pacing advice and no number. When a red flag was logged on race day, `red_flag_note` stands and `race_note` is left
out (1.4.6). Without plan tracking, without an active plan and in key mode the server does not know the
race, so there is no note; a race that is only on the Garmin calendar has none either.

### Rules version 6 (shadow)

New in 1.4.2, by default only in shadow (from 1.4.5 `RULES_V6=on` applies it, see [below](#with-rules_v6on)): the server works out what version 6 would recommend and writes it
to its log. The answer stays version 5's in every key: `level`, `flags`, `recommendation`, `caps` and
`rules_version` (5) are exactly what version 5 gives, and the answer has no version 6 field, so
Claude cannot pass a shadow verdict on as advice. Advice stays on version 5 until after the A race
(the owner's call); a test checks that every answer is the same with the shadow on and off.

**What version 6 adds: a cap carried over.** Version 5 reads only the check-in of the report's date,
so a fever logged yesterday caps nothing today when you have not checked in yet. Version 6 carries
a check-in's cap to the next days:

| Check-in of an earlier day | Carried cap | Ends when |
|---|---|---|
| `symptoms` `chest_fever_aches` | `rest` | a later check-in says `none` (or `nose_throat`, which then carries `no_hard`), or 7 days pass |
| `symptoms` `nose_throat` | `no_hard` | a later check-in says `none` (or `chest_fever_aches`, which then carries `rest`), or 7 days pass |
| `pain` 4 or more, or `sharp` | `no_hard` | a later check-in gives pain under 4, not sharp, or 7 days pass |

- Symptoms and pain are carried apart, each from the latest check-in of the 7 days before that
  answered it. A check-in that left the field out (`null`) is "not asked", never "gone".
- A check-in of the report's date that answers the field decides alone: version 5 caps it, or it
  says the cap is gone. Nothing of that field is carried then.
- **Why 7 days.** The IOC's 2022 consensus on acute respiratory illness in athletes and its
  companion review (54 studies, 31,065 athletes) put the mean length of symptoms at 7 days, and
  found little evidence on days to return; so 7 days is an expiry, not a return-to-play rule. An
  expiry at all, because a "sick" that nobody clears is a known failure of other coaches. Pain has
  no such figure: it gets the same 7 days, so the shadow tests one plain rule.
- A carried cap acts like the same cap of version 5, on the code version 5 left: `rest` makes it
  `rest`, `no_hard` is the [pain cap](#pain-cap) table with the same planned workouts. So version 6
  is never weaker than version 5.

**How it runs.** With the check-in on (`CHECKIN=on`) and the version 5 read done, the server reads
the check-ins of the 7 days before the report's date from its own database (one more read, at most
3 seconds on today's report, which also reads the red-flag marks with it, and 1 second on another date, after the version 5 read; never Garmin; from 1.4.5 with every `RULES_V6` setting, for
[the notes](#notes-beside-the-rules)). A failure or a slower read is one warning line
(`checkin: the earlier check-ins lookup failed (<class>)` or `... took longer than 3.0s`)
and no shadow and no note from it; the rest of the answer is the same. A report more than 83 days back has no shadow: its 7 days
before start past the 90 days check-ins are kept.

**How to read the shadow.** On a report date a cap is carried, the log has one line (INFO), once
per date while the server runs (a restart can add one more for the same date):

```
rules v6 shadow: report 2027-01-12: differs; carried from 2d
```

It holds only the report's date, `same` or `differs` (whether version 6 would give other advice
than version 5), and how many days before the oldest carried check-in is. No recommendation code,
no cap kind (`symptoms` or `pain`), no symptom, pain value, location or Garmin value is in it, so
the line does not tell what the athlete reported. It is written the first time a full
`get_daily_status` of that date carries a cap; a later report of the same date (after a workout,
say) writes no new line. No line means nothing was carried. To count the days version 6 would have
changed the advice, search the log for `rules v6 shadow:` and `differs` (Railway: the service's
**Logs**; Docker: `docker compose logs app | grep 'rules v6 shadow'`; the local install: Claude's
MCP log for the server).

The two codes and where each cap comes from are on a second line at DEBUG level, written on every
full report:

```
rules v6 shadow detail: report 2027-01-12: v5 as_planned, v6 rest; carried symptoms 2d
```

The server logs INFO and above, so this line is not written in normal use (no setting turns it on):
it is for tests, and for a developer who runs the server with the logger `garmin_ext.plans` at
DEBUG. A code with a cap kind tells the symptom class (`v6 rest` with `symptoms` can only be
`chest_fever_aches`), which is why it stays out of the INFO line. To check a `differs` day by hand:
version 5's code is that day's `recommendation` in `get_daily_status`, and `get_checkins` (the
check-ins stay 90 days) with the table above gives version 6's.

**The setting.** `RULES_V6` (app service only):

- unset or `shadow` (the default): as above;
- `off`: no shadow line (the earlier check-ins are still read, for `symptom_note`);
- `on` (1.4.5): version 6 gives the advice, see below. The log says so once per process, at the first status, at
  level INFO: "daily rules version 6 is applied (RULES_V6=on)". It takes a restart; back to `shadow` or unset, and
  another restart, gives version 5 again (nothing is stored);
- any other value runs as `shadow`, with one warning line at the first status.

#### With RULES_V6=on

Off by default: with every other setting the answers are version 5's. With `on`, each full status has
`rules_version` 6 and two rules more, applied after version 5's caps. `level`, `flags` and `in_range` stay as they were.

1. **A carried cap** from the table above goes into `caps`, after version 5's, with `source` `carried_symptoms` or
   `carried_pain`, `from` (the date of the check-in), `days` and `changed`. Its `advice_en` is version 5's for the same
   cap (for a carried `rest` that is the referral sentence) and ends "This is carried over from the check-in of
   2027-01-10: check in today, symptoms included, to update it." `symptom_note` is then left out, except for `log_feedback`'s sharp pain,
   and `plan_swap` counts a carried cap like version 5's.
2. **Race day.** On the date of a race of your active plan (A or B), `as_planned` and `no_planned_workout` become
   `race_day`: "Race day." (`race_note` says that the rules judge training days). It is no advice to race and no pacing. Every
   code that holds a caution stays (`as_planned_may_stop`, `shorten`, `zone2_or_shorten`, `short_zone2_or_rest`,
   `rest`, `no_recovery_data`), so does `done_today`, and any cap wins over it. The day before keeps its training
   advice, with `race_note`.

[A red-flag day](#a-red-flag-day) comes after both rules: no carried cap stands beside it, and it is no `race_day`.

With `on` the earlier check-ins get up to 3 seconds, like the first read. When they cannot be read while the check-in is on
(the database does not answer, or the report is more than 83 days back), `missing` has `checkin_earlier`: a cap may be
carried that this answer does not know of. Without `CHECKIN=on` only the race day applies.

**Before you turn it on**, count what it would have done: the shadow's log lines, or a replay of the stored
check-ins. Ask Claude for the check-ins of the last 90 days, save the answer of `get_checkins` as a JSON file and run
`python3 scripts/replay-rules-v6.py checkins.json` in a checkout. It prints counts only (days replayed, days with a
carried cap, days it is stricter than version 5's caps), no date and no answer of yours, and says "too few" under 20
days. It does not know the level or the planned session, so its "stricter" is the most days the advice could differ.

### level_reason

New in 1.3.0, on the full status (not the probe): `{"code": ..., "flags": [...]}`, from the same
function as the level, so the two never differ (`red_flag_logged` is set after it, together with the level). It is an answer field only and changes no rule.

| `code` | Level | When | `flags` |
|---|---|---|---|
| `red_flag_logged` (1.4.6) | red | sharp pain or `chest_fever_aches` was logged today ([A red-flag day](#a-red-flag-day)) | `[]` |
| `red_flag` | red | any red flag of the data | the red flags' ids |
| `no_sleep_or_readiness` | incomplete | no red flag, and sleep and readiness both missing | `[]` |
| `three_yellow_flags` | red | 3 or more yellow flags | the yellow flags' ids |
| `yellow_flags` | yellow | 1 or 2 yellow flags | the yellow flags' ids |
| `no_flags` | green | no flag fired | `[]` |

A red flag wins over missing data, and missing data wins over yellow flags, as in the level rule. The
ids are in the order of the flag table above. `no_flags` with a short `in_range` means few rules could
run; `missing` says which values were absent.

### rules_checked

New in 1.4.5, on the full status (not the probe): `{"checked": 1, "of": 8, "not_checked": [...], "low": true}`.

- `of`: the rules that apply that day, 9 or 8. `recovery_incomplete` applies only with a hard or long session still to
  do, or when the calendar could not be read.
- `checked`: those that had every value they read, whether they fired or not. `short_sleep` counts as checked when
  `sleep_debt` fired in its place, and `load_rising` when `load_spike` did.
- `not_checked`: the ids of the others, in the order of the flag table; `missing` names the values they lacked.
- `low`: `true` when fewer than half were checked. Only then the report text has one more line under the level, "Data:
  only 1 of 8 rules had their values", and the morning report page says it in place of "every metric is in range".

It is an answer field only: no flag, level or recommendation reads it, so `rules_version` stays 5. In key mode 4 of the
9 rules never have their values (readiness, load and the calendar are not in Garmin's Personal API), so a normal
morning there reads 5 of 9 and is not `low`.

### explain

New in 1.4.0, on the full status (not the probe): a list with one entry per flag in `flags`, in the order
of the flag table, so an answer can say why a flag fired and what would clear it without working it out
again. With no flag it is an empty list, `[]`; the field is always there. Rules in `in_range` get no
entry: `in_range` already says they found nothing, and a distance to the line there is not a concern. It
is an answer field only: it reads the values the rules read and changes no flag, level, threshold or
recommendation, so `rules_version` stays 5.

Each entry has:

- `id`: the flag.
- `value`: the value the rule compared, as the answer reports it (`recovery.hrv`, `recovery.rhr`,
  `recovery.sleep_hours`, `recovery.readiness`, `load.acwr`, `recovery.recovery_hours`; the 7-day HRV
  average for `hrv_low_trend`).
- `threshold`: what it was compared with, with your baseline applied (`low_hrv`: the 7-day average minus
  10 ms; `high_rhr`: the 7-day average plus 5 bpm; `hrv_low_trend`: the low end of the balanced range).
- `margin`: how far past the threshold `value` is, never negative, in `unit` (`ms`, `bpm`, `h`, or
  `null` for readiness and ACWR). It can be 0: HRV `<= 50` fires at 50.
- `days`, only for the rules over several days (`hrv_low_trend`, `sleep_debt`): one row per day, `d0`
  the report day, then `d-1` and `d-2`, each with `value`, `threshold` and `margin`.
- `rule`: the exact comparison, with `<` or `<=` as the rule has it.
- `to_clear`: the smallest change of one input that would clear the flag, with every other value as it
  is: `input` (the answer path), `op` (`>=` or `<=`), `value`, and `change` from today's value. It is
  on the step the input is reported at (whole ms, bpm and readiness points, 0.01 h of sleep, 0.01 of
  ACWR, 0.1 h of recovery time), so a strict rule gives the next step: HRV `<= 50` clears at `>= 51`,
  recovery time `>= 6` at `<= 5.9`. For `hrv_low_trend` and `sleep_debt` the earlier days are past, so
  the input is today's value (the 7-day HRV average, last night's sleep). Clearing `load_spike` by the
  ratio can leave `load_rising`, and `recovery_incomplete` also clears when no hard or long workout is
  left; the sentence says so.
- `to_clear_none`: `null`, or why there is no `to_clear`. The one value is `garmin_status`: `load_spike`
  from Garmin's ACWR status, a category Garmin sets, not a number (`threshold`, `margin` and `unit` are
  then `null`, and `value` is the status).
- `en`: one English sentence with the same numbers. For `hrv_low_trend` and `sleep_debt` it says what this
  flag would have needed ("With the night before as it was, this flag would have cleared with last night's sleep
  at 6 h or more."): the flag, not the level, and no past value that could still change.

An example, last night's HRV 48 ms against a 7-day average of 60 ms:

```json
{"id": "low_hrv", "value": 48, "threshold": 50, "margin": 2, "unit": "ms",
 "rule": "recovery.hrv <= recovery.hrv_7d - 10",
 "to_clear": {"input": "recovery.hrv", "op": ">=", "value": 51, "change": 3}, "to_clear_none": null,
 "en": "Low HRV: last night's HRV 48 ms is at or below 50 ms (7-day average 60 ms minus 10 ms). It would clear at 51 ms or more, with the other values as they are."}
```

The tests record the decisions of 37 days before the field existed
(`ext/tests/fixtures/daily_status/explain_golden.json`) and check that they are unchanged.

## Calibration

The thresholds are general starting values. After about four weeks of reports, compare
the flags with how you actually felt: on the report page
([morning report recipe](../recipes/claude-ai-morning-report/README.md)), tap
good / ok / tired each morning. The one-time routine in
`recipes/claude-ai-morning-report/calibration.md` then counts how
often each flag fired on days you felt fine or tired, and proposes at most five one-step
threshold changes in the page's calibration tab (it needs at least 14 days with a feel
pick). It changes nothing itself. With the history store and the check-in on, the offline
[own-history backtest](backtest.md) counts the same thing over every stored day, with
intervals. To apply a proposal, edit `THRESHOLDS` in `ext/daily_status/consts.py` (or
`ext/weekly_status/base.py`), bump `RULES_VERSION`, run the tests and deploy. A changed threshold changes the public API: see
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
rules and `RULES_VERSION` are the same in both modes (key mode has no plan, so no logged pain; the
check-in and its caps work: see [Rules version 5](#rules-version-5)).

The morning report recipe stores these statuses on a private claude.ai page:
[recipes/claude-ai-morning-report/README.md](../recipes/claude-ai-morning-report/README.md).
