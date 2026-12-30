# Weekly status

`get_weekly_status` covers the 7 days ending `end_date` (default yesterday) against the 7
days before: HRV 7-day against 28-day average, average sleep and nights under 6 h, volume
per sport, load (acute, chronic, ACWR), plan completion, the week's long session (aerobic
decoupling), VO2max and training status, weight, and gear mileage.

From 1.4.5 the answer says when the week is not over, that is when `end_date` is today or later: `week_in_progress`, after
`end`, with `days` (7), `days_elapsed` (the days that are over: 6 when the week ends today, 0 when it is still ahead)
and a fixed `note_en`. The text has one line for it under the level. The totals, averages and `change_pct` are as
before, of the days so far against a full week; no flag and no level reads the mark. The default week ended yesterday
and has none.

Planned sessions often move a day or two, so a planned workout is done when Garmin linked
an activity to it, or an activity of the same sport was recorded on the planned day, up to
1 day earlier or up to 2 days later (as many workouts as possible and, among those ways, as
many on the planned day as possible: same-day matches first; one activity per workout, and
only activities of the report's week up to today). The week has one set of edges for both
sides: workouts dated in the week, activities started from its first day at 00:00 up to
the end of the week or today, whichever comes first (by the watch's local start time, else
the GMT start read in `REPORT_TZ`). A workout dated after today is not due yet: it is
never matched to an activity, the plan line says how many are still ahead, and it is left
out of `completed`, `completion_pct` and `low_completion`; if Garmin already linked an
activity to it, it counts in `done_early` instead, so the share never passes 100%. Garmin's
schedule list carries no date the workout was created, so the 1-day early limit is what
keeps a session done days before the plan from counting. The plan line gives how many of
the due workouts were done and how many of those on the planned day; in the JSON, `plan`
holds `scheduled`, `due` (dated up to today), `completed`, `on_planned_day`, `moved` (done
on another day), `upcoming` (dated after today), `done_early` (upcoming, already linked by
Garmin), `linked` (Garmin's own links) and `completion_pct` (completed of due; null when
nothing is due yet). The daily status keeps the same-day rule. With `DONE_BY_SIZE=on` (off by default,
[Done by size](daily-status.md#done-by-size)) an activity must also reach half of the workout's planned time or
distance; as many workouts as possible still count.

With plan tracking on (`PLAN_TRACKING=on`, see [Training plans](training-plan.md)), the
answer also has `training_plan`, right after `plan`: the stored training plan's sessions of
the 7 days from `start`, as `planned`, `done`, `partial`, `missed`, `replaced`, `moved` and
`open` (not settled yet); a multisport plan (sessions of more than one sport) adds `by_sport`,
the same counts for each sport with sessions that week (`swim`, `bike`, `run`; `tri` for a
triathlon race), and the text names the done sessions per sport; a fitness plan whose block ends in the week or within 7 days after it adds
`block_ends`, the sentence the daily status gives, also at the end of the text's line; or `null` when there is no active plan (a draft is never counted), it has no session in
those days, or its database read failed. Before counting, the report refreshes the plan's
links from its 14 days of activities and the week's calendar (the daily status's two days
cannot settle a session as missed; a failed activity search settles nothing, and a full page
of 100 activities settles nothing before the day after its oldest one), then counts from that same read; the text adds one
"Training plan" line. Best effort: when the database does not answer within 3 seconds, or no
account id is found (in the week's HRV or sleep answers, else the last used device's profile
number, else an activity's owner), `training_plan` is left out, exactly as with plan
tracking off. It feeds no flag and no level, `RULES_VERSION` stays the same,
and key mode has none.

Since 1.2.5, when you logged effort or pain by date in the week (`log_feedback` with `date`, for a coach's
session or any other that is not the plan's: [feedback by date](training-plan.md#feedback-by-date)), the
answer also has `feedback_by_date`, after `training_plan`: `days` (records), `rpe_max`, `pain_days` (pain
above 0), `pain_max`, `pain_4_or_sharp_days` and `by_day` (`date`, `rpe`, `pain`, `pain_location` from the
fixed list, `sharp`), numbers only; the text adds one "Logged by date" line. It needs no plan. It is read
after the plan lookup and left out when nothing was logged, when that lookup did not answer, or when the
database does not answer within 3 seconds. It feeds no flag and no level.

The long session's aerobic decoupling compares heart rate against power (or speed) in the
first and second half, so it only means something when the effort was even. `long_session.steady`
says whether it was: `true` for an indoor session (virtual ride, indoor cycling, treadmill), or
outdoors when a ride's variability index (normalized ÷ average power, from the FIT file) is at
most 1.10 and the climbing is below 300 m per hour (a run: below 100 m per hour). When
`steady` is `false`, `decoupling_pct` is still given but `interpretation_code` is
`not_applicable` ("Uneven effort (hills or coasting): drift is not meaningful"); `null`
means the data could not tell (no ascent in the file or chart) and the reading is the usual
one. When the drift comes from the activity's chart instead of the FIT file, only the
climbing in its elevation samples is checked. Since 1.4.4 the FIT file's halves are equal in recorded time
(before: in number of records, which differs when the watch records at uneven intervals); the chart's are equal in
samples. No flag or level reads the drift, so `RULES_VERSION` stays the same.

For a leg of a triathlon or a brick whose FIT file holds every leg, the FIT file's value counts only when the leg it
was computed for has this activity's sport and duration (since 1.4.5); else the details chart gives it, or it is missing.
When another leg of the same sport also has about this duration (within 5%), the analysed leg must be at least 30 seconds
closer to the activity's duration; legs that cannot be told apart get no value from the file, and neither does any leg
of a file that does not say when its legs started. An e-bike leg is a ride here.

With the [morning report recipe](../recipes/claude-ai-morning-report/README.md), the cloud
routine adds the weekly report to the page's weekly tab on Sundays.

## Morning check-ins

Since 1.4.0, with the [morning check-in](tools.md#morning-check-in) on (`CHECKIN=on`), the answer also has
`checkins`, right after `sleep`: the check-ins stored for the week's dates, as stored. It is read from the
server's database, never Garmin, within 3 seconds; when the switch is off, or that read fails or is slower,
there is no `checkins` key and the answer is as before. It works in both Garmin modes, feeds no flag and no
level, and `RULES_VERSION` stays the same.

- `days`: the days of the week (7); `checked_in`: the days with a stored check-in.
- `by_day`: one entry per day with a check-in, oldest first: `date`, `feel`, `legs`, `symptoms`, `pain`,
  `pain_location`, `sharp` (`null`: not answered), and `record_caps`, the caps that record sets under
  [daily rules v5](daily-status.md#rules-version-5), as `log_checkin` lists them: `rest`, `no_hard`,
  `shorten`. These are the record's caps, not that day's report: `shorten` acts only on a day a flag fired,
  `no_hard` moves only a hard or long session, and that day's `get_daily_status` (its `caps[].changed`)
  says whether a cap moved the recommendation.
  So a note on the week says "the check-in set a cap", never "training was capped".
- `record_cap_days`: the days whose `record_caps` is not empty.
- `symptoms` and `legs`: the days with each answer (`none`, `nose_throat`, `chest_fever_aches`; `fresh`,
  `normal`, `heavy`, `sore`). A field not answered is not counted.

```json
"checkins": {"days": 7, "checked_in": 3, "by_day": [
  {"date": "2026-03-02", "feel": 3, "legs": "heavy", "symptoms": "none", "pain": 0,
   "pain_location": "none", "sharp": false, "record_caps": []},
  {"date": "2026-03-04", "feel": 2, "legs": "sore", "symptoms": "nose_throat", "pain": 5,
   "pain_location": "knee", "sharp": false, "record_caps": ["no_hard", "shorten"]},
  {"date": "2026-03-05", "feel": 4, "legs": null, "symptoms": null, "pain": null,
   "pain_location": null, "sharp": null, "record_caps": []}],
 "record_cap_days": 1,
 "symptoms": {"none": 1, "nose_throat": 1, "chest_fever_aches": 0},
 "legs": {"fresh": 0, "normal": 0, "heavy": 1, "sore": 1}}
```

The text adds a "Morning check-in" part after Recovery: the days checked in and whose check-in sets a cap,
the days per symptom group and legs answer, and one line per day when the text stays within its 300 words (the day
lines are the first to go). Check-ins are kept 90 days, so an older week has none, and from 1.4.1 neither has a
week whose first days are past the 90 (before, it counted only the days still kept).

## Weekly status rules v3

v3 (from v2): `completed` and `completion_pct` count only the workouts already due
(`completion_pct` = completed of due, v2: completed of scheduled), and a workout still
ahead that Garmin already linked counts in the new `plan.done_early`, not in `completed`
(v2 counted it, so the share could pass the due workouts); `plan.due` is added. Workouts
and activities share the same week edges.

v2 (from v1): a planned workout counts only when done on its day, 1 day earlier or 2 days
later, never after today (v1: on any day of the week), with `plan.moved` and
`plan.upcoming` added; the long session's decoupling reads `not_applicable` when the effort
was uneven (`long_session.steady` added).

| Flag | Fires when | Level |
|---|---|---|
| `hrv_down` | 7-day HRV average ≤ 28-day average − 5 ms, or below your balanced range | yellow |
| `short_nights` | 3 or more nights under 6 h (a night's hours rounded to 2 places, as `get_daily_status` reads them; from 1.4.1) | yellow |
| `volume_jump` | total hours ≥ 1.3 × the week before, which had at least 3 h | yellow |
| `load_high` | Garmin's ACWR status is HIGH or VERY_HIGH | red |
| `low_completion` | under 70% of the workouts due by today done (on the day, 1 day earlier or 2 days later), with at least 3 due | yellow |
| `gear_near_limit` | a gear item at 90% or more of its maximum distance | yellow |

The level counts flags as the daily one does; it is `incomplete` only when HRV, sleep and
volume are all missing.

The 14 days of activities come in one request of at most 100. When Garmin's answer holds
100, some may be cut, so the comparison with the week before is not trusted: `volume` is
listed in `missing`, `volume.change_pct` is null and `volume_jump` does not fire. The other
volume numbers are those of the activities received, the text answer adds a line saying last
week may be incomplete, and for the `incomplete` level volume then counts as missing.

## When a value cannot be read

Garmin changes the shape of its answers without notice. A value that is there but has the wrong type (a text where a
number belongs, a list for a date) is left out, never read as 0, and the report says so (since 1.4.5). An empty value is
ordinary and reads as absent: an empty text, a planned workout's link to activity 0, and an empty answer (Garmin's way to
say "no activities").

- an activity's duration or distance: the hours or km it belongs to are null and listed (`volume.run.hours`,
  `volume.total_hours`), and with an unreadable duration of a run or ride there is no long session. The other sports keep
  their numbers, in the text too, where a line names the ones that are not known;
- an activity whose day or sport cannot be read: no volume at all, as when the activity search failed;
- a night, an HRV week, a weigh-in or a gear item: listed as `sleep.<date>`, `hrv.<date>`, `body.weigh_ins` or `gear`;
  the averages are over the others;
- a planned workout's day, type or link: no `plan` numbers; a training device's record: no `load` (never another
  device's).

The server log gets one line with the names of the parts, never a value. `compare_periods` follows the same rule.
A number is only checked for its size: one past 2^53 counts as unreadable, and a smaller one is shown as Garmin gives it,
however unlikely.

## In key mode

In `key` mode the weekly status still reads HRV, sleep, activities and weigh-ins. Load, fitness
(VO2max and training status) and the plan (scheduled, completed, on the planned day) are
always null; `gear` is an empty list, and `gear` is listed in `missing`. The long session's
decoupling comes only from its FIT file. The flags `load_high`, `low_completion` and
`gear_near_limit` never fire; HRV, sleep, volume and weight work as in `full` mode. The answer
carries a `key_mode_note` field, and its markdown text ends with that note. The rules and
`RULES_VERSION` are the same in both modes.
