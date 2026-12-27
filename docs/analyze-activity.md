# Analyze one activity

`analyze_activity` (from 1.4.0) answers "how was today's swim?" or "did I hit my intervals?" for one
activity. The server matches the laps to the planned workout, groups reps into sets, classes the lengths
of a pool swim, and adds the threshold it used and the morning's context. Claude only explains the numbers.
It only reads Garmin, and the daily status rules are not touched. By default it uses no database and writes
nothing; two switches add to it: with `ACTIVITY_FEEDBACK=on` it reads how the athlete said the activity felt
([below](#how-it-felt)), and with `ANALYSIS_STORE=on` it keeps its numbers in this server's database for
`get_metric_trend` ([below](#stored-analyses)). It works in both Garmin modes.

```text
analyze_activity(activity_id, response_format="concise")
```

- `activity_id`: the activity's id, from `get_activities` or `get_activities_by_date`.
- `response_format`: `concise` (totals, one row per set, the blocks, flags and `missing`; at most about
  1,500 tokens) or `detailed` (also every rep, or every length of a swim, up to 300 rows; past them a swim's
  `fins_suspected` lengths still come, and `rows_not_shown` counts the rest).

Every answer carries `rules_version` (`ANALYSIS_RULES_VERSION`, its own number: 3 since 1.4.8, 2 in 1.4.7, 1 before),
`thresholds_used` (every rule value it applied) and `missing`: each value Garmin did not give, with a
reason. A missing value is never estimated.
A value Garmin sent with the wrong type counts as missing too: `laps` or `swim.lengths` then names the laps or lengths
it was in, and every other lap and length keeps its number (since 1.4.5).
At most 1,000 laps and 5,000 pool lengths are read; in `full` mode `missing` says when there were more.

## What it answers

| Part | What it holds |
|---|---|
| `activity` | Type key, sport, local date and start time, lap count, where the laps came from (`splits` in full mode, `fit` in key mode), and for a swim with heart rate the HR source |
| `totals` | Duration, moving time, distance, average and max HR, load; for a ride average and normalised power |
| `workout` | Whether a planned workout is linked, and how the laps met its steps (`step_index` or `lap_order`); `planned_date` when it was planned for another day; `source` when it came from the server's own copy; `power_share_pct` when the whole ride was at another share of its targets ([below](#a-ride-at-another-ftp)) |
| `sets` | One row per set: reps, rep size, `first_lap` and `last_lap`, target, mean, % of target, bands, spread, fade, HR drift. A swim set: rep distance (in yards in a yard pool: `"100 yd"`), mean time, pace per 100 m, spread and fade in seconds, HR drift, fins-suspected lengths |
| `legs` | A multisport activity only: one row per leg with its own activity id ([below](#a-triathlon-or-a-brick)) |
| `reps` | How many reps, how many are in sets, and the bands of all of them (runs, rides) |
| `swim` | Pool length in metres; lengths counted as `normal`, `fins_suspected`, `drill`, `rest`; kick and length-error lengths; the normal lengths' median time, strokes and SWOLF per 25 m and best 25, 50 and 100 m; the first 10 fins-suspected lengths, each with its number `n` and lap |
| `thresholds` | The sport's threshold with its value, date and source |
| `context` | Last night's sleep, the morning's readiness, the day before's activities and load (an activity with load 0 counts as 0) |
| `feedback` | Only with `ACTIVITY_FEEDBACK=on` and a record for this activity: rpe, sRPE, equipment, the usual rpe and `felt_harder_than_usual` ([How it felt](#how-it-felt)) |
| `flags` | `targets_scaled_suspected`, `fins_suspected`, `length_errors_suspected`, `kick_lengths_suspected`, `wrist_hr_in_water_low_confidence`, `felt_harder_than_usual` |

A concise example (a synthetic pool swim, shortened):

```json
{"kind": "activity_analysis", "rules_version": 3, "format": "concise",
 "activity": {"id": 9100000001, "type": "lap_swimming", "sport": "swim", "date": "2026-03-17",
              "start_local": "07:00", "laps": 62, "source": "splits", "hr_source": "wrist_assumed"},
 "totals": {"duration_min": 60.4, "moving_min": 58.6, "distance_m": 1300, "avg_hr": 104, "max_hr": 128, "load": 41.0},
 "sets": [{"set": 2, "reps": 4, "rep": "25 m", "first_lap": 15, "last_lap": 21, "mean_s": 24.0, "pace_100m": "1:36",
           "spread_s": 2.6, "fade_s": 2.6, "hr_drift": 0, "fins_suspected": 4},
          {"set": 8, "reps": 2, "rep": "100 m", "first_lap": 55, "last_lap": 57, "mean_s": 153.3, "pace_100m": "2:33",
           "spread_s": 15.7, "fade_s": -15.7, "hr_drift": 6, "fins_suspected": 0}],
 "swim": {"pool_m": 25.0, "lengths": {"normal": 48, "fins_suspected": 4, "drill": 0, "rest": 33},
          "normal": {"lengths": 48, "median_s_per_25m": 38.5, "median_strokes_per_25m": 17.0,
                     "median_swolf_25m": 56.0, "best_s": {"25": 30.2, "50": 68.8, "100": 145.5}}},
 "thresholds": {"swim_threshold_pace": {"value": "2:00", "unit": "min/100m", "date": "2026-03-17",
                "source": "estimate_from_pool_swims_8_weeks", "swims_used": 5, "includes_fins_lengths": true}},
 "context": {"sleep": {"date": "2026-03-17", "hours": 7.1, "score": 78},
             "readiness": {"score": 61, "level": "MODERATE"},
             "previous_day": {"date": "2026-03-16", "activities": 1, "load": 58.0}},
 "flags": ["fins_suspected", "wrist_hr_in_water_low_confidence"],
 "workout": {"linked": false, "match": null}, "missing": []}
```

## Analysis rules v3

The rules live in `ext/analyze_activity/` (the package's docstring, and `RULES` in `rules.py`). Any change
to a rule or a value raises `ANALYSIS_RULES_VERSION`, and the CHANGELOG lists the old and the new values.

**The planned workout.** The Garmin calendar entry that Garmin linked to this activity; else the one entry of the same
sport, with no activity linked, that has the activity's workout id, or else exactly its name: that day's, else one from two
days before to one day after (since 1.4.7; until 1.4.8 only when the day had none); else the day's only one of the sport. Two
or more: no link, and `missing` says why.
The "Zwift - " that Zwift puts before a workout's name does not count (since 1.4.8, rules version 3).
`planned_date` then says its day. Laps meet steps by the step number Garmin puts on each lap; when the laps carry none
(Zwift writes one lap per block), by order, when there are as many laps as steps run (a last lap under 60 s
may be extra) and at least 80% of the timed or measured steps are within 15% (or 5 s) of their lap. Key mode
has no calendar: it reads the workout steps the watch wrote into the activity file, when it ran one.

**A workout Garmin dropped.** Garmin takes a workout that a coach's service synced off the calendar once it is done, and
its targets go with it. With `ANALYSIS_STORE=on` (since 1.4.8) the server keeps its own copy of each planned workout it
reads: today's and tomorrow's when you ask for the daily status, and the one an analysis linked. When the calendar gives no
entry that is surely the activity's (linked by Garmin, or with its workout id or exact name), the copy with that id, or
else that name, from the same days is used, and `workout.source` is `server_saved_copy`. The day and the sport alone never
pick a copy, nor is one used that the calendar links to another activity, or one that does not fit the laps while the day has
another workout. Copies know no more than that: when a plan uses one name for two workouts within three days and Garmin has
dropped the first, the second can be compared with the first one's targets, if its laps fit them; `planned_date` then shows the
other day. A workout without a Garmin workout id (some Garmin Coach sessions), or one the server never read while it was on the
calendar, has no copy, so ask for the daily status on the
morning of the workout, or the evening before. The copy is the workout as last read (of two with one
name that day, the one read last): a later change by the coach is not in
it. It holds the steps' numbers and code words and a keyed hash of the name, never text
([SECURITY.md](../SECURITY.md#how-the-analysis-store-behaves)).

**Reps and targets.** A rep is a lap whose step is not a warm-up, cool-down, recovery or rest. Its target is
the step's own range on Garmin: watts (a % FTP range times the FTP), pace, or heart rate. A zone number or a %
of max HR is not a target here. `pct` is the lap's average over the target's midpoint, in whole percent; the
band is `in_range` inside Garmin's range, `near` outside it by at most 5% of the midpoint, else `off`. These
bands are this server's own, not TrainingPeaks' colours.

### A triathlon or a brick

Garmin records a multisport activity as one parent activity with an activity of its own per leg. Since 1.4.8 (rules
version 3) the answer for the parent has no `sets` or `reps` (its laps are the legs, not reps) and lists `legs`, in order:
type, sport, start, time, distance, average HR and power, and the leg's `id`. Call `analyze_activity` with that id for the
leg's own analysis. The transitions are legs too. At most 10 legs are read, one Garmin call each. When Garmin names no
legs, `legs` is in `missing`; Garmin Connect then shows each leg with its own id. The field the ids come from
(`metadataDTO.childIds`) is not documented by Garmin.

### A ride at another FTP

New in 1.4.8 (rules version 3). A workout from TrainingPeaks reaches Garmin in watts, made from the FTP set there. Zwift
runs the same workout from the FTP set in Zwift. When the two differ, every lap misses Garmin's watts by the same share,
and "0 of 40 in range" would be wrong. So a ride gets no `pct` and no bands when all of these hold:

- at least 8 laps, easy ones too, have a power target, and the highest target is at least 1.5 times the lowest;
- at least 80% of those laps are within 10% of their median share of the target;
- that median is more than 10% away from the middle of the target;
- more than half of those laps are outside their own target range.

The answer then keeps the planned targets, gives the share in `workout.power_share_pct`, and has the flag
`targets_scaled_suspected`. The server cannot tell another FTP from an intensity changed in the trainer app. A rider who
misses only the hard laps still meets the easy ones, so their reps are judged as before.

**No planned workout.** Laps of at least 10 s split into work and easy by power (a ride with power) or speed
at the largest gap, when the work laps average at least 1.25 times the easy ones; otherwise every lap is work.
Similar laps still form sets with mean, spread and fade, but every target is null and `missing` says so. A
target is never made up. So a steady run with auto-laps can be one set of nearly every lap, and so can real reps with the
watch paused in the rests: the server cannot tell them apart. The tool's description and the workout-review skill tell
the model to call these laps, most likely a steady session, and not intervals unless you say they were.

**Sets.** Consecutive reps with the same target and a duration (a run or swim: or distance) within 10% of
the first rep's, two or more. Fade is first minus last as a percent of the first (positive: the last rep was
lower or slower); HR drift is the last rep's average HR minus the first's. `pct` is the set's mean as a percent
of the middle of its target range (100 is the middle), not a distance from the range. A swim set has no
percent: `fade_s` is the last rep's seconds minus the first's (positive: the last was slower; the example's
-15.7 means the last rep was 15.7 s faster) and `spread_s` the slowest minus the fastest. `first_lap` and
`last_lap` are lap numbers, not length numbers. From 1.4.1 the tool's description says all this, tells Claude
to quote a length's `n` (only the detailed answer has every length's) and never to count lengths or work out a
percentage itself.

**Pool lengths.** Each length is `rest` (no distance), `drill` (Garmin's stroke type is drill, from the
watch's Drill Log; never inferred), or else `normal` or `fins_suspected`. Per stroke, the medians of speed and
strokes come from that stroke's lengths with more than 2 strokes, when there are at least 8 of them. A length
is `fins_suspected` at 1.3 times the median speed or more AND 70% of the median strokes or fewer; inside a set
(laps of one distance, rests under 180 s) that already holds two such lengths, 75% of the median strokes is
enough. It is always "suspected": the server guesses from speed and strokes. Guards: a length 1.9 times the
median speed or more, or 0.55 times or less with 1.6 times the strokes, is a suspected Garmin length error (a
missed or extra turn); 2 strokes or fewer is a suspected kick length. Both stay `normal` but count in no
statistic. Times and strokes are per 25 m in every pool (a 25 yd pool too); SWOLF per 25 m is time plus
strokes; the best 25, 50 and 100 m come from consecutive normal lengths of one lap. The pool length is in
metres in both modes (the FIT file stores metres for a yard pool too: 25 yd is 22.86 m, 50 yd 45.72 m). In a
yard pool (20, 25, 33⅓ or 50 yd) a set's rep is named in yards: 4 lengths of 25 yd are `"100 yd"`, not
`"91 m"`.

**Length numbers.** Every row of the detailed length list and every `swim.fins_suspected` entry carries `n`,
the length's number in the swim: 1 is the first length, rest lengths count. It is the number `log_feedback`'s
`lengths_override` takes as `length`.

**Heart rate in the water.** A wrist sensor reads poorly in water. A swim's HR carries the flag
`wrist_hr_in_water_low_confidence` unless the activity file shows a chest strap (key mode). Full mode cannot
see the sensor, so it assumes the wrist (`hr_source: wrist_assumed`).

**Thresholds.** A ride: Garmin's cycling FTP. A run: Garmin's lactate threshold pace and HR. A pool swim: the
swim threshold pace the swim plan estimates from the pool swims of the 8 weeks to the activity
(`plan_swim.estimate_threshold`). That estimate uses whole-swim pace, so lengths swum with fins count in it
(`includes_fins_lengths`).

**Context.** At most three Garmin calls: the sleep filed under the activity's day, that morning's readiness
(full mode), and the day before's activities. It never calls `get_daily_status`.

**Declared lengths and equipment** (`ACTIVITY_FEEDBACK=on`, full mode, a record for the activity). The rules
above run first; then the athlete's classes replace theirs. A declared length (`lengths_override`, length 1 is
the swim's first length, rest lengths counted) keeps its class: `normal`, `fins`, `drill`, `rest` or `kick`; a
length with no distance takes only `rest`. Equipment with `fins` turns every `fins_suspected` length into a
declared `fins` length. Equipment without fins turns them into `normal` lengths, with a note. An equipment list
given empty (`[]`) declares no equipment: the `fins_suspected` lengths become `normal` too, with the note
"Declared: no equipment". Equipment never given declares nothing, and the suspicion stays. The normal-length
statistics then use these classes.

**Felt harder than usual.** The athlete's usual rpe is the median of their earlier records of the same sport and
intensity band: the 180 days before the activity's day, at most the 50 newest, this activity left out
(`felt_harder_days` 180, `felt_harder_records_max` 50). With at least 5 of them (`felt_harder_min_records`),
`felt_harder_than_usual` is true when this rpe is at least the median + 2 (`felt_harder_rpe_over_median`). It
compares the session only with the athlete's own sessions; it feeds no other rule and never `get_daily_status`.

## Full and key mode

| | `full` | `key` |
|---|---|---|
| Laps and lengths | Garmin's splits | The activity's FIT file, read by `ext/analyze_fit.py` (see below) |
| Planned workout | The Garmin calendar | Only the steps the watch wrote into the file |
| Thresholds | FTP, lactate threshold, swim estimate | Swim estimate only (FTP and lactate threshold are in `missing`) |
| Readiness | Yes | In `missing` |
| HR source of a swim | Assumed wrist | Wrist or strap, from the file |

In key mode the server reads the FIT file in a worker thread, never on its event loop, for at most 20 s, and at
most two files at a time. A file over 8 MiB (a 24-hour ride with power, heart rate and GPS each second is about
5 MB), a damaged archive, a file that takes longer, or a call while two files are being read gets no laps, and
`missing` says why. The history worker's stored analyses wait up to 25 s for a free slot instead, then put the
job back for a minute without using an attempt ([History worker](history-worker.md#stored-activity-analyses)). Only the lap, length, workout step, session and device messages are kept; a lap's lengths
must follow the previous lap's.

Garmin calls go through the call guard like every tool's ([How it works](how-it-works.md)): the activity
first, alone, so a login or rate-limit failure stops there. An id Garmin has no activity for answers "No data:
Garmin has no activity with this id. Check the id (ids come from get_activities or get_activities_by_date);
repeating the same call will not help."

## How it felt

With `ACTIVITY_FEEDBACK=on` (full mode; [Training plans: feedback per
activity](training-plan.md#feedback-per-activity)) and a `log_feedback` record for this activity, the answer
changes in two places:

- A pool swim's lengths follow the athlete's declared lengths and equipment ([the rules](#analysis-rules-v3)).
  When the record declares something about the swim (equipment given, even empty, or declared lengths), the
  `swim` block gains `fins` and `kick` counts and a `feedback` part: `lengths_declared`, and `fins`, which
  says where the fins lengths come from (`declared` or `suspected`, null when there are none). A declared length
  has `"src": "declared"` in the detailed list.
- A `feedback` block: `rpe`, `srpe` (rpe x moving minutes), `equipment` (null when none was given, `[]` for
  none), `usual_rpe` (`median`, `n`, `days`, or
  null with the reason in `missing`) and `felt_harder_than_usual` (true, false, or null without enough earlier
  records); the flag `felt_harder_than_usual` when it is true.

With the switch off, in key mode, or without a record for the activity, the answer is the same byte for byte as
without the switch. The record is read under the account the history index recorded, as `log_feedback` stores
it; if Garmin names another owner for the activity, nothing is read.

## Stored analyses

With `ANALYSIS_STORE=on` ([Tools: stored activity analyses](tools.md#stored-activity-analyses)) each answer is
also kept in this server's database, never Garmin: the parts a compact numeric extract can give again (activity
type, sport and date, the totals, sets, reps, the swim block and its flags; numbers and code words only) and the
extract itself (per lap: time, distance, speed, power, HR, the matched step's kind and target range; per length:
lap, time, distance, strokes, stroke, the class it starts from, the athlete's declared class; the declared
equipment). The answer itself never changes. A new rules version re-derives the stored parts from the extract
without calling Garmin; `get_metric_trend`'s swim and set numbers come from these same rules, so a trend's value
for a session is the number this tool gives. A declared length or equipment logged after the analysis reaches
the stored numbers when the activity is analysed again. A call in which the calendar, the planned workout, a
ride's FTP or the feedback store failed answers as usual (the gaps are in `missing`) but keeps a stored analysis
of the same rules version as it is.
