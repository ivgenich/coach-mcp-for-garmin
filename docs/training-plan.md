# Training plans (preview)

With `PLAN_TOOLS=on` the server builds a plan for a race from your own Garmin numbers by fixed, versioned rules,
and shows it: weeks, sessions, pace bands, warnings and the checks that every rule holds. A race can be a run from
3 km to the marathon (5K, 10K, half, marathon or a custom distance), a bike event, a swim event or a triathlon,
and a plan can hold several sports ([Plan rules](#plan-rules-v7)).
The read tools only preview. With `PLAN_WRITES=on` too, `plan_commit` and `plan_cancel` write the plan's own
workouts to the Garmin calendar after the user approved (see [How plan writes behave](#how-plan-writes-behave)).
With `PLAN_TRACKING=on` the server also tracks the active plan's sessions against your activities (`plan_activate`
starts or stops following a stored plan) and stores RPE and pain (`log_feedback`), in its own database only, never in Garmin ([Tracking](#tracking)), and reviews each week
(`plan_review_week`): proposals that only hold or reduce load, applied only after the user approves
([Weekly review](#weekly-review)).

Since 1.2.2 it also builds a plan with no race: a [fitness plan](#fitness-plan) that grows toward the hours a
week you want to reach and holds there.

## Turning it on

| Variable | Value |
|---|---|
| `PLAN_TOOLS` | `on` (default `off`) |
| `PLAN_WRITES` | `off` (default); `on` (it needs `PLAN_TOOLS=on`) adds `plan_commit` and `plan_cancel` |
| `PLAN_TRACKING` | `on` (default `off`; it needs `PLAN_TOOLS=on`): links finished activities to the active plan's sessions and serves `plan_activate` and `log_feedback` ([Tracking](#tracking)) and `plan_review_week` ([Weekly review](#weekly-review)); with `PLAN_WRITES=on` too, also `plan_apply_changes` |
| `ACTIVITY_FEEDBACK` | `on` (default `off`; it needs `PLAN_TRACKING=on`; from 1.4.0): `log_feedback` also takes a Garmin `activity_id`, one record per activity ([Feedback per activity](#feedback-per-activity)) |

`PLAN_TOOLS=on` needs `HISTORY_SEARCH=on` (the previews are kept in the same Postgres, schema `history`; a
local install uses `LOCAL_DB` instead, [Local database](local-database.md)) and
`GARMIN_AUTH=full` (Garmin's Personal API key does not serve the lactate threshold, the race predictions or
the calendar). Set it on the app service only: `--check-config` refuses it on `ROLE=worker` and
`ROLE=enqueue`. With `HISTORY_FORGET=yes` the plan tools are off, like the history tools. The default
configuration is unchanged: without `PLAN_TOOLS=on` the server has exactly the tools it had before.

With Docker, `scripts/setup.sh` sets `HISTORY_SEARCH=on` and, in `full` mode, `PLAN_TOOLS=on` when you answer
yes to its history question ([Docker](deploy-docker.md#history-search-and-training-plans)). It never sets
`PLAN_WRITES` or `PLAN_TRACKING`: add those to `.env` yourself, then run
`docker compose up -d --force-recreate app`. Run `--plan-cleanup` there with
`docker compose exec app python /opt/garmin-ext/launch.py --plan-cleanup`.

## The plan tools

`plan_assess`, `plan_preview` and `plan_get` read and preview. The others: `plan_commit`, `plan_cancel` and
`plan_apply_changes` ([How plan writes behave](#how-plan-writes-behave)), `plan_activate` and `log_feedback`
([Tracking](#tracking), [Feedback](#feedback)) and `plan_review_week` ([Weekly review](#weekly-review)).

| Tool | Use it for | Reads |
|---|---|---|
| `plan_assess` | Is the goal realistic? The last 8 weeks, the start values and a verdict for the plan `plan_preview` would build from the same arguments | Garmin |
| `plan_preview` | The whole plan to race day, stored as a draft | Garmin, then Postgres |
| `plan_get` | The stored plan again, without Garmin (only this account's plans): the one with `plan_id`, else the active plan, else the draft previewed most recently | Postgres only |

The arguments are plain text: `race_date` (YYYY-MM-DD), `race_distance` (`5k`, `10k`, `half`, `marathon`,
`custom`; [Race distances](#race-distances)), `distance_km` (only for `custom`: 3 to 42.195), `goal_time`
(H:MM:SS), `b_races` (`2027-02-05:tri_half,...`; kinds `tri_full`, `tri_half`, `tri_olympic`, `tri_sprint`,
`run`, `bike`, `swim`), `run_days` and `rest_days` (`mon,tue,...`), `long_run_day`, `quality_per_week` (0-2),
`max_long_km` (10-32; from 6 for a 5K, 8 for a 10K; the distance's own cap also holds) and
`blocked_dates` (YYYY-MM-DD dates with no run, separated by commas; a trip changes the verdict);
`plan_preview` also takes `overrides` (a JSON list, see [Overrides](#overrides)),
`plan_id` and `course_id` (the A race's course from `get_courses`, for [race pacing](#rules-12-and-13)). A plan
with no race takes `goal` `fitness` with `plan_sports`, `target_hours` (or `sport_hours`) and `weeks` in place of
the race arguments ([Fitness plan](#fitness-plan)). A bad
argument answers `Invalid input: ...` with a fixed text, never the value.

What the tools read from Garmin: the run activities of the last 8 full weeks (distance and date only), the
lactate-threshold speed, Garmin's race predictions, VO2max, today's stats (the profile id, only for the
account fingerprint) and the calendar from today to the race (each workout's date, sport and whether
`get_daily_status` would call it hard or long, and its estimated duration and distance). The workouts of the
next 14 days are read with their steps (at most 14 workout reads, the same workout once), so a calendar
workout is hard or long by exactly the rules `get_daily_status` applies (a structured workout by its steps and
the athlete's thresholds, the cycling FTP read when a ride's power target needs it); later workouts, and any
whose details could not be read, are judged by name and estimate, as `get_daily_status` judges an unreadable
workout. Until 1.2.0 every calendar workout was judged by its name alone, so the two tools could
disagree about the same workout (a structured ride with power intervals was easy in the plan and hard in the
status). The plan's own workouts
(written by `plan_commit`, known by their Garmin workout id in the plan database) are not counted as fixed
sessions; a workout of yours named `Coach ...` is (only while the database cannot be read is the name taken
as the plan's own). Since plan rules v2
they also read, for the planned load: every sport's activities of those 8 weeks (date, sport, duration,
distance and Garmin's training load; never names) and Garmin's acute and chronic load today, 14 and 28
days ago (three training-status reads). `plan_preview` with a `course_id` reads that one course too;
without one it reads no course.

The answer is compact JSON: `kind` (`training_plan`), `rules_version` ([Plan rules](#plan-rules-v7)), `race` (the A
race: date, distance, goal time and its race pace; a [fitness plan](#fitness-plan) has `fitness` in its place),
`start` (the start values the plan grows from, such as km0, the longest recent run and the LT pace), `summary` (the
weeks, the peak week and the peak long session; per sport in a plan of several sports), `b_races` (each B race with
its mini-taper and recovery days), `assumptions` (what a plan of rides, swims or several sports assumed, such as the
race's duration), `quality_resolved` (in a plan of several sports, the quality sessions a week each sport plans
from), `weeks` (each with `kind`, `phase`, `target_km`, `planned_km` and the sessions
with `key`, `date`, `role`, `km`, `pace` and a `structure` text), `warnings` (ids with dates), `feasibility`,
`what_if`, `invariants` (`ok`, `failed`, `checked`), `missing`, `overrides` (`applied`, `refused`),
`window` (the next 7 days rendered from the exact Garmin workout JSON `plan_commit` sends),
`calendar` (the calendar's own sessions of the next 14 days: date, sport, minutes, km, hard, long and
`hard_basis`, `steps` when the workout's steps decided hard, `name` when only its name and estimate could; the
plan works around them and the load cap counts them, but the weeks list only the plan's sessions, so a week the
calendar already fills shows few of the plan's own; answered, never stored),
`acwr` (the planned load, see rule 12), `race_pacing` (only with a `course_id`, rule 13),
`stored` (`plan_id`, `version`, `changed`), `inputs` and `content_hash`. `inputs` gives the inputs the plan
uses: a plan without runs (a swim or bike race alone) leaves out `run_days`, `long_run_day`,
`quality_per_week`, `max_long_km` and `long_share`, which it never uses (the stored version keeps them, as
`content_hash` counts them). `plan_assess` lists a VO2max
Garmin did not give in `missing` (`vo2max`), as it lists the threshold speed. When no plan can be built from the same
arguments (an account with no training yet), `plan_assess` gives `feasibility.verdict` null with the reason in
`feasibility.why`, since `plan_preview` refuses them too (since 1.4.5; before, it could say `feasible`).

### Session keys

A session's `key` is the day the plan placed it and its slot: `YYYYMMDD-run` for a run, `YYYYMMDD-race` for the
A race and `YYYYMMDD-b` for a B race (`20261206-run`); a plan with rides, swims or bricks also uses `-bike`,
`-swim` and `-brick` (below). A run plan has at most one session a day (a multisport day one per slot), so the key is unique,
and it does not depend on the day the plan is built: `plan_preview` rebuilds the plan with today's numbers each
time, and the same planned session keeps its key, so what is stored by key (the Garmin workouts `plan_commit`
wrote, the tracking links, feedback, review changes) still names the same session. When the session of a day
changes (another role, distance or pace), it keeps the key and its Garmin workout is replaced. An override that
moves a session (`move`, `swap`, `long_run_day`) keeps its key, the day it was planned on: after a swap, the key
`20280112-run` can name the run now on 14 January (its `date`).
A replaced workout's old
row is kept as `<key>~<hash8>` (or `~<hash8>-<n>`) until it is deleted from Garmin; the tools take only session
keys. Every key is checked (`plan_store.key_ok`: the shape and a real date) where it comes in: `log_feedback`,
`overrides`, the stored rows and links, and the argument check before a tool runs.

Multisport plans (rules v4, 1.2.0) use all six slots: `-run`, `-race`, `-b`, `-bike` (a ride), `-swim` (a swim)
and `-brick` (the run off the bike, the same day as its ride). A session's sport is its `sport` field (written only
when it is not a run), else its key's slot. A day then holds at most one session per slot, at most one run (`-run`
and `-brick` together) and at most two sessions, counted by the day in the key. `plan_store.check_day_sessions` refuses any version body that
breaks this before it is stored (`plan_preview` answers "not stored: a day holds too many sessions (...)"), and
`plan_writes.commit_ops` checks it again before it builds ops. The sport comes from the key, so the sports
needed no migration of their own. `log_feedback` takes `-bike`, `-swim` and `-brick` keys like any run, with the ride and swim pain
locations (`shoulder`, `neck`, `elbow`, `wrist`, `upper_back`).

Only pre-release builds of the plan builder wrote week-numbered keys (`w03-long`); migration
`004_date_session_keys.sql`, which converted them, is a no-op since 1.2.4 and keeps its version number.
`plan_cancel` and `--plan-cleanup` never stop on a row whose key the store does not take: it is logged with a
fixed text, left as it is and counted as failed, and the other workouts go on.

## AI roles

The tool descriptions give the chat model two roles; neither decides a number.

- Intake interviewer (`plan_assess`): asks once for what it does not know (race, goal, B races, run days,
  rest days, long-run day, blocked dates) and never invents a value.
- Coach critic (`plan_preview`): reads the warnings, feasibility and invariants and explains the risks. It
  may propose edits only as `overrides`; the server refuses any edit that adds load or breaks a rule, and the
  critic reports the refusal instead of working around it.

The Claude project instructions repeat this ([recipes/coach-project/instructions.md](../recipes/coach-project/instructions.md)).

## Plan rules v7

Every plan is built by fixed rules: the same inputs and the same Garmin numbers give the same plan, byte for byte
(`content_hash`). The rules are plan rules version 7 (`RULES_VERSION` in `ext/plan_engine/__init__.py`; every number is in
its `RULES`, a 5K's, 10K's or custom race's own numbers in `RULES["by_distance"]`). Each plan answer carries it as
`rules_version`; a plan stored under an older version says `rules_changed` until it is previewed again.

In short, for a run plan:

- **Weeks and volume** (rules 1 and 2): weeks run Monday to Sunday, from base and build to peak and taper; the
  weekly km start from your last 4 weeks and grow by at most 8% a week, with a deload after every 3 normal weeks, a
  peak ceiling from your biggest recent weeks, a taper and a race week. A reduced week is never made up.
- **Sessions** (rules 3 to 6): the long run grows by at most 2 km a week, up to half the week (or your longest
  recent run), a time cap and the distance's longest long run; quality sessions follow the phase and the
  distance's mix within dose caps; paces are bands of your lactate-threshold speed; hard and long days never
  touch, counting the sessions already on your Garmin calendar.
- **B races, feasibility and checks** (rules 7 to 9): a B race gets a mini-taper and easy days after it; the plan
  says whether the goal is `feasible`, `ambitious` or `unrealistic`; every rule is checked again on the finished
  plan (`invariants`).
- **What-if and blocked dates** (rules 10 and 11): variants of the goal and the long-run share; a blocked date gets
  no run and its km are not made up.
- **The load cap and race pacing** (rules 12 and 13): when the server's load model tracks Garmin's, no planned day
  goes over an acute:chronic ratio of 1.3, by cutting sessions, never by adding load; with a course, a pace per
  climb.

The sections below give each rule as it is today: [Rules 1 to 11](#rules-1-to-11) and
[Rules 12 and 13](#rules-12-and-13) for every plan with runs, then the [race distances](#race-distances), the
[bike](#a-bike-a-race), [swim](#a-swim-a-race) and [multisport](#triathlon-and-plans-of-several-sports) plans,
[B races and overrides](#b-races-and-overrides-in-every-sport), the [fitness plan](#fitness-plan), the
[warning texts](#warning-texts-and-their-numbers) and the
[weekly review and what-if](#weekly-review-and-what-if-in-every-sport). Rules versions 5, 6 and 7 were fixes that
still hold; [Rules history](#rules-history) lists each, with the plans it changed.

### Rules 1 to 11

These rules hold in every plan with runs, with a race distance's own numbers ([Race distances](#race-distances)).
The other sports' plans follow them where their sections say so.

1. Weeks run Monday to Sunday. A new plan's week 1 starts next Monday (today when today is a Monday); the
   rest of this week (week 0) has easy runs only. A rebuild of an existing plan (`plan_preview` with its
   `plan_id`) keeps that plan's week grid: week 1 where it first started, and the same phases, deloads and
   quality kinds. Once week 1 has begun, this week is planned as the week of the grid it is (its long run and
   quality stay, checked by the invariants again, with the usual fallbacks and warnings when a rule now fails),
   never as a week 0, and the weeks before it are not planned again. Nothing is planned for today or an earlier
   day: the new version keeps the stored version's sessions up to today and every past week whole, so it
   holds the plan's whole history and tracking, `log_feedback` and `plan_review_week` still find them. The
   engine plans the rest around them (`build_plan(history=...)`): the stored days of this week are fixed
   sessions of it, so the days after today keep hard days apart from them, get the week's target less the
   larger of the kept km and the km the week as planned had on those days (nothing is made up), plan no long
   run or quality kind the kept days already hold, and never reuse a kept session's key (a session moved by
   an override keeps the key of the day it was planned on; a new session on a day whose key it holds takes
   the stored version's key of that day). The volume chain (rule 2), the long-run step (rule 3) and rule 7's
   references go on from the stored weeks, and km0, the longest run and the biggest week are the ones the plan
   was first built with (stored with each version as `basis`, never in the answer), so the weeks the plan
   itself planned and the athlete then ran never move them. The peak ceiling is the race distance's own from
   those numbers: a rebuild to another distance (a marathon plan rebuilt as a half) gets the new distance's
   ceiling, never more than a new plan of it allows. A plan stored before `basis` existed gets one from its
   own stored numbers on its first rebuild (km0 from the weeks it was built on while the snapshot still holds
   them, else the value its rounded `start` km0 and first weeks' targets allow; a past week's base from the
   target its next stored week grew to; the ceiling from the week it capped), and that rebuild stores it on
   the same version (no new version or token). A week `plan_review_week` cut counts as planned at its cut
   size: the accepted change updates `basis` (the week's base less the km taken off, and a `cap_week` or
   `cut_week` stays with the week), so a rebuild keeps the cut on the days after the review day and the weeks
   after it grow from the week as cut, and the invariants count that week as cut. The invariants run on the
   whole merged plan: a problem the kept days have on their own is history (`invariants.history` and the
   warning `history_rule`), any other one fails, so the newly planned days keep every rule against the kept
   ones. An override of a kept day is refused (`past_day`). With the same inputs, a rebuild on any later day
   plans no day differently from the stored version. The last week is the race week. Phases from the end: taper (the race week, and the week before it in
   plans of 10 weeks or more), peak (1 week from 8 weeks, 2 from 11), then base (4/9 of the rest) and build.
2. Weekly km: the start (km0) is the mean of the last 4 full weeks. A normal week grows by at most 8% on
   the last normal week, counted as planned: when the easy-run cap (or the run days) holds a week below its
   target, the next weeks grow from the km it got, not from the target. A week whose long run and quality
   sessions alone pass its target is cut easy runs first, then the long run, then quality; but when the cut
   would drop the long run whole while a quality session is left, the last one goes first (warning
   `quality_too_small`), so a small week keeps its long run (a quality session alone is all hard time, and
   rule 4 would drop it too, leaving the week empty and the weeks after it growing from 0). Days lost to
   today and the days before it (a plan built on a Monday plans nothing on today), blocked dates and fixed
   calendar sessions are not a shortfall (the week counts what it would have had without them), nor is the
   100 m rounding of each session. A shortfall never takes the km the weeks grow from under 0.78 x km0
   (`base_floor_of_km0`, at most the week's own target, and at most what a clean week of the same run days,
   with no calendar items, places at that size), so a week a fallback leaves near empty does not collapse
   the plan, while a week the easy-run cap or the run days hold down every week still grows the next ones
   from the km it got; `growth_cap` fails a normal week after week 1 with a 0 km target. No weekly target
   goes above the peak ceiling, max(1.3 x the biggest full
   week of the last 8 weeks, km0 + 25 km); once reached it holds, deloads still apply, and the warning
   `peak_capped` gives the numbers. After every 3 normal weeks comes a deload at 0.78 x the last normal
   week. A reduced week is never made up afterwards. Taper: 0.70 x the peak week, never more than the last
   normal week; race week: 0.45 x the peak week, pro rata to the days before the race, the race not counted
   (the peak week as planned too). Deload, B-race, taper and race weeks scale the normal weeks as they got
   them, never the floor above it, so no deload or taper is above the normal week before it (`deload_depth`
   and `a_taper` fail one, counting that week's km before an ACWR cut and rule 7's cut).
   A half marathon has its own, lower ceiling (`rules.by_distance`): max(1.2 x the biggest full week,
   km0 + 18 km).
3. Long run in a normal week (a long session of any sport held flat: `long_held`, below): at most
   min(max(0.50 x the week's km, the longest run of the last 8 weeks),
   3 h at the long band's slow edge (v1-v3: 0.70 x LT; v4: the slower of that and the band shown), the last normal week's long run as placed + 2 km (21 or more days out, a shortened one
   included, ratio cuts too, so a week cut to 23 km is followed by at most 25 km (a ratio cut never takes a
   normal week's long run below the last normal week's, rule 12, so it can only take back the +2 km); one
   rule 7 holds around a
   B race does not count; before any, the longest run of the last 8 weeks, never under the easy minimum of
   4 km), `max_long_km`, 32 km; 24 km for a half marathon). No long run is under the easy minimum: a week
   whose long run would be (a small week, a reduced week, rule 7's cap around a B race) has none, and its
   easy runs take the km (rule 7's cut stays off; when that leaves less than one easy run, rule 7 takes back only
   what is past one easy run of the minimum, and what of the long run no run took counts as its cut, not as a
   shortfall); `long_cap` fails a long run under it. A deload whose long run the factor takes under the minimum says
   so: `long_run_dropped`, "week 4: the deload's long run (3.0 km) is under the 4.0 km easy minimum: easy runs
   instead"; so does a long run the late-long limit below takes under it; a week whose every long-run day sits next
   to a hard calendar session or race says `long_dropped`, and `q1_dropped` for its quality run, as a week with no
   day at all. A long run that still leaves the week's other km under one easy run once the other fills had their
   turn (the easy runs, rule 4's easy run on a spare day), with a run day free and that leftover over a tenth of the
   week, is shorter by what one easy run needs and an easy run takes the day, else the week has easy runs instead
   (`long_run_dropped`, "week 14: the long run (4.5 km) leaves 2.1 km of the week's 11.6 km, under one 4.0 km easy
   run, and shorter by that it would be under the easy minimum: easy runs instead"); a leftover within a tenth keeps
   the long run, as the rides do. Before this a half's deload on three run days ended 22% under its target with no
   word, and a run beside other sports with a 7 km week planned a 4 km long run and nothing else, so each week,
   growing from what was planned, fell. A week with a blocked date yields as the week without it would: its long run
   is as short, and an easy run that would go on the blocked date is not placed (the date's share, dropped, not
   moved); before, a blocked date kept the long run from yielding, so blocking the day of a week's easy run made its
   long run longer. Not in a week with a calendar session.
   Reduced weeks scale the long run. Within 21 days of the A race no long run is longer than 0.80 x the peak long run
   (the longest long run of a normal week 21 days or more out; before there is one, the longest run so far:
   the longest of the last 8 weeks or a long run placed before it). The cap applies on the day the long run
   lands, also when it moved a day, before the 80%-easy check and the easy runs fill the week. So a peak week
   inside those 21 days (14 for a 5K or 10K) has a shorter long run than the build weeks before it, by design:
   the longest long run of the plan comes 3-4 weeks out and the last ones keep the legs fresh for the race
   (G16's peak weeks run 19.1 km,
   then 15.2 km, 14 days out, after 18.9 km in the build; G4's 25.6 km after 32.0 km). The week's `phase` names
   its place in the build-up of volume, not of the long run. After a gap,
   a normal or deload week with no long run that has a blocked run day or no run at all (travel, a week
   off; a week whose long run is the calendar's, on a day not blocked, is no gap), the first normal week's long run returns to the last normal week's long run before the gap, with
   no +2 km that week; the step resumes the week after. Deload and B-race long runs in between change
   nothing: 22.4 km, a travel week, a deload at 17.4 km, then 22.4, 24.4 and 26.4 km (with no ratio cut; a
   ratio cut, rule 12, can take a week's +2 km back, never the return week's 22.4). `long_step`
   checks the same sequence on the finished plan. A long run that a reduce-only override (`rest`, `easy`,
   `cap_km`, `cap_long`, `cap_week_km`) shortened or removed is not the step reference and a week such an
   override emptied is not a gap: the step, the cap and the 80% easy check (rule 4) count those sessions as
   built, so the next long run keeps its planned km (see [Overrides](#overrides)). Every plan needs long runs
   (a 5K or 10K too, counted 14 or more days out, its `late_long_days`): `long_cap` fails when no normal week
   21 or more days out has one while one of them had
   no blocked date, fixed session or B window and its long-run day was still to come (a plan built on its
   long-run day plans nothing on today), no fixed hard session or race next to every day its long run may go
   on, and no full-distance triathlon under 10 days before it (rule 7 makes that long run easy), nor one whose
   long run the yield took whole (`long_run_dropped`: the km the week keeps beside its quality and strides runs
   hold no long run and one easy run of the minimum).
4. Quality by phase: threshold, intervals, marathon pace, with dose caps (threshold 10%, intervals 8%,
   marathon pace 20% of the week's km) and at least 80% of the week's time easy. A week with a quality session
   or a long run has an easy run (or strides run) when a run day is free and its target leaves the easy
   minimum beside them (not in a week with a blocked date or a fixed session): when rule 4 drops a quality
   session after the easy runs were sized, an easy run takes its km. The races are not counted in the 80%. The
   quality session rule 4 drops becomes an easy run of its km on its own day (at most the easy cap, a long run
   rule 7 holds and a B mini-taper day's 8 km; under the easy minimum it goes), in the race week a strides run
   of its km. In a week with no other easy run, no blocked date or fixed session, and not on a B window day,
   that easy run also takes the week's leftover km, up to the same caps, as the easy run on a free day did
   before. Before the owner's second live test of 1.2.0 it was removed unless it was the week's only run or in
   the race week, so a week whose other days could not take its km (a blocked long-run day) planned about half
   its target with that day empty. A blocked date's share is never called capped (`volume_capped` "easy runs
   stop at the easy cap" read the dropped share of a blocked day). Strides stay at
   6 x 100 m, which
   `get_daily_status` classifies as easy.
5. Pace bands are fractions of the lactate-threshold speed: easy and long 0.70-0.80, threshold 0.97-1.03,
   intervals and strides 1.05-1.10. Without an LT speed the steps have no pace target and `lt_speed` is
   listed as missing. A band outside 1.5-7.0 m/s leaves its steps without a pace target too, listed as
   `pace_targets.<band>` in `missing` with the warning `band_out_of_limits` (`bands_match_roles` fails a
   band dropped without them).
   - Garmin's marathon prediction (or the half's, converted by Riegel's formula) anchors the easy and long
     bands, because a Garmin LT that reads fast puts 0.70-0.80 x LT close to marathon pace: easy 0.82-0.90
     and long 0.82-0.92 x the speed of the marathon's realistic time (the prediction, or the 0.93 x LT time
     when that is slower, as a plan without a goal paces). Without those predictions the LT multiples stay. Whenever there
     is a marathon pace (the MP sessions'), the easy band's fast end is at least 30 s/km slower than it and
     the long band's at least 20 s/km (the slow end scales alike); `bands_match_roles` checks both.
   - Garmin's 5K and 10K race predictions anchor the harder bands when there is one (a missing one is
     converted from the other by Riegel's formula, t2 = t1 x (d2/d1)^1.06), because a Garmin LT close to
     the 5K pace makes LT multiples faster than the athlete races: intervals run from the 5K pace to its
     3K equivalent, never faster; a threshold band whose fast end is faster than the 10K pace moves down
     until its fast end is the 10K pace, never faster (a 10K pace faster than the 5K pace counts as the 5K
     pace), and its slow end is then no slower than the half-marathon pace. Its slow end should stay at
     0.91 x LT or faster, so `get_daily_status` still calls it hard; when the moved band (0.97/1.03 of the
     10K pace to it) would end slower than that, the 10K bound wins and `threshold_anchor_conflict` warns:
     the band narrows to 0.91 x LT (at most to half its width) or, when the 10K pace is even slower, keeps
     its width below it (the warning names "Garmin's 10K prediction pace", or "the 10K pace from Garmin's 5K
     prediction", in every race: until the app test it said "the 10K pace", which in a 15 km plan read like a
     10K plan's text) (only in a plan with a run step in the threshold band: before the owner's second live
     test a 5K with `quality_per_week` 0 warned it too). Without a 5K or 10K prediction the LT multiples stay.
     Strides keep 1.05-1.10.
   - Marathon pace (the race pace of the MP sessions; a half's for a half) and the feasibility check use
     one source. With a goal: the goal pace +-1.5%, clamped to 0.85-0.96 of LT (a half's 0.85-1.02,
     `rules.by_distance`, up to the fastest goal its feasibility accepts) (`mp_clamped`), but never
     raised past the fastest goal feasibility accepts; an ambitious goal faster than that (it fails only
     `goal_vs_prediction`) keeps its pace and warns `goal_beyond_feasible` with that fastest pace and its time,
     labelled (`goal pace 4:48/km is faster than 4:51/km (0:48:30), the fastest goal feasibility passes without
     calling it ambitious; 10K race-pace steps keep the goal pace`; before the owner's second live test it put
     the corrected goal, a different number, beside that pace unlabelled). Without a
     goal: the pace of the realistic time (Garmin's prediction, or the 0.93 x LT time when that is slower). With
     a goal out of reach (it fails `goal_vs_threshold` or `goal_unrealistic`, verdict `unrealistic`): the pace
     of feasibility's `corrected_goal_s`, the fastest goal that passes every goal check (until the app test the
     realistic time, slower than goals the checks pass). Neither is sped up to the sanity band
     (`mp_below_band` says so instead); an out-of-reach goal warns `goal_beyond_feasible` with that pace and no
     other (`goal pace 3:24/km is out of reach (a goal check fails): 5K race-pace steps use the corrected goal
     0:20:00 (4:00/km)`, a fictional prediction of 0:20:15; 0:21:00 before the app test; before the
     verifiers' review it also named the threshold check's faster accepted pace). The answer's
     race pace is `race.marathon_pace` (its v3 name) for the marathon and the half and `race.race_pace` for
     every other distance; until the app test a 5K, 10K or custom race answered `marathon_pace` beside
     `race_pace`. Before the owner's live test of 1.2.0 an out-of-reach goal was clamped to the band's
     top: a fictional 5K goal of 0:17:00 against a corrected 0:21:00 raced at 110% of LT, neither pace, and
     the warning said "MP sessions keep the goal pace". Without a goal the warnings name where that pace
     comes from ("Garmin's prediction 3:45:00", or "0.93 x the lactate threshold speed (3:52:00)"); until the
     1.2.0 live test they said "the corrected goal", which a plan without a goal does not answer. A prediction
     off the whole minute is given as Garmin gives it, with the whole minute up the paces use ("Garmin's
     prediction 4:20:20, rounded up to 4:21:00"); until the app test the text gave the rounded time as
     Garmin's prediction. The pace
     warnings name the race's own steps: MP sessions for a marathon, else `5K race-pace steps`, `10K ...`,
     `half-marathon ...` or `15.0 km ...`; a triathlon's run leg or the runs beside another race name them by
     the leg's band (`Standalone marathon pace sessions (not the triathlon's run pace)`, `Half-marathon pace
     sessions ...`). Without a goal or a prediction there are no MP targets (`marathon_pace` missing).
6. Placement: long run first, then Q1 and Q2, so that no two hard-or-long days touch, counting fixed
   calendar sessions, the races and the weeks before and after. When a session does not fit, a fallback
   (Q2 dropped, long run moved, Q1 as strides, long run dropped) warns with its dates (`q1_dropped` instead
   of `q1_to_strides` when no strides run took Q1's place: no free run day, rule 11, a week too small, or
   the ACWR cap dropped it); a
   long run off its long-run day for any reason (a blocked day, a B window, hard days) warns `long_moved`, with
   the reason ("the long run moved off its day: 2027-01-10 is blocked", "... is in a B race's window", "... is
   not open for a run", else "the long run moved one day to keep hard days apart"); a week whose long run an
   applied edit removed (a `rest` on the day it moved to) no longer warns it. Before the re-review of the
   owner's second live test every `long_moved` said "to keep hard days apart", and the warning stayed after
   such an edit. The long run tries
   its day, the day before, then the day after. A long-run day that is a rest day or not a run day (runs
   Monday to Friday, the long run left on Sunday) moves the long runs to the run day nearest to it in the
   week (the later of two equally near: Friday), with one warning, `long_run_day_not_a_run_day`; that week's
   long run then tries every run day of the week, nearest first, still never next to another hard day. A
   week whose run days are all blocked gets no run and one warning, `no_runs_blocked`, instead of the
   fallbacks.
   The calendar's long and hard sessions count (1.2.0 app test, the same in every sport and plan): a long
   calendar session of a sport (one `get_daily_status` calls long, or one whose estimated distance, or a ride's
   duration, is at least 0.8 x that week's long target of the sport) is that week's long session of the sport.
   The plan places no other long session of it that week, and none within 2 days of it in the weeks around it
   (the long session tries its other days, else that week has none; a run week with a day that near counts as
   a calendar week for rule 2 and `long_cap`). The week's long target stays off its other sessions of the sport (rule 2 counts it as the calendar's share, and the load cap's floor is 0.6 x the target
   less it), so the easy runs do not swell by the long run's km. For a run week that target is the long run
   without rule 3's gap, so a blocked date before it moves no km to the easy runs. Every other calendar session of the sport counts
   toward the week too (C1, "a calendar session counts toward the week"): its own km (a run with only a duration:
   its minutes at the easy pace; a ride: its minutes; a swim: its metres; none given: one day's share of the
   week) comes off the week's target before the plan sizes its own sessions of the sport, never under 0, so a
   calendar's km are no longer planned on top of a full week. Warning `calendar_volume` ("the runs on the
   calendar on ... count toward this week's 43.2 km (65.0 km): they leave nothing of it, so the plan places no
   run of its own this week"; or "they leave 22.2 km of it to the plan's own runs"; "no long run of the plan
   this week" when what is left is under the easy minimum). Such a week stays a calendar week for rule 2 (no
   shortfall), and `acwr_floor` names the calendar sessions in the held days' load ("the Garmin calendar's
   sessions on ... count in that load and the plan never cuts them"). A hard calendar session of a sport is one of
   that week's quality sessions of the sport: the plan places one fewer hard quality session (the last of the
   week's kinds first), and the spacing of hard days applies around it as before. Each choice is a warning
   dated with the calendar's date: `calendar_long` ("the long run on the calendar on 2027-12-18 is this
   week's long run: the plan places no other long run this week (the 25.6 km of the week's long-run target stay
   off its other runs)"; a week with several long calendar runs names them all in one warning, "the long runs
   on the calendar on ..., ... and ... stand in for this week's long run", dated with each; or, dated with the
   week, "no long run this week: its days for one are within 2 days of the long run on the calendar on ...")
   and `calendar_quality` ("the hard run on the calendar on ... counts as
   one of this week's quality sessions: the plan places one fewer"). A swim week the calendar's long swim stands
   in for gives its share in `volume_capped` before the metres not placed, which are the target less the swims
   and that share ("so the week ends at 3200 of 7900 m (1 swim); the long swim on the calendar on ... stands in
   for the week's long swim (3200 m); the other 1500 m are not placed: ..."). The invariant `calendar_counted` fails a
   long session of the plan in a week with a long calendar session of its sport, or within 2 days of one.
   Before the app test the plan placed its own long run and quality sessions beside the calendar's (two long
   runs in a week, or a long run the day after the calendar's), and a week whose long run had no day spread its
   km over the easy runs.
7. B races: a 4-day mini-taper (0.6, strides only), the race, then easy recovery at 0.5 for 6 days after the
   race day (a 7-day window with the race: a Friday half-distance triathlon is followed by easy runs only
   through Thursday; 7 days after it and a warning after a full-distance triathlon). A peak week inside a B block becomes a B week (warning
   `b_race_in_peak`); the A taper never moves. The factors are per day: an easy run on a mini-taper or recovery
   day is 0.6 or 0.5 of a full easy day of the same week (also when the recovery reaches into the next
   week); a window day that would fall under the easy minimum gets no run. A B race in the A-race week (or
   before week 1) is not planned around (`b_race_ignored`); one in the week before it is, with
   `b_race_in_taper`, and no session is placed on a B race day. Three limits hold (`rules.b_race`), and each
   lowers only, warning `b_race_capped` with the dates:
   - a long run 5 to 13 days before a B race that races a run (a `run` B race or a triathlon) is at most 0.70 x
     the peak long run so far (rule 3's reference: the longest long run of a normal week 21 or more days before
     the A race placed before it; before one, the longest run so far; with neither, as in rule 3, no limit). A
     `bike` B race holds no long run before it (owner decision for 1.2.0: the hold keeps the legs fresh for a
     race's run, and a ride race has none); it keeps its other protections (no run on its day, the easy window
     days, the hard-day spacing, the first long run after it). Before, a 10K with a bike B race lost its long
     runs' km 5-13 days before it;
   - each run on a mini-taper day is at most 8.0 km (still 0.6 of a full day and strides; the cap only
     lowers), also when the mini-taper starts in week 0;
   - the first long run after a B race is at most 0.70 x that reference (0.60 after a full-distance
     triathlon). It is the long run of the first long-run day after the race's recovery days (rule 6's
     weekday; after a full-distance triathlon also 10 or more days after it: a long run sooner becomes an easy
     run, at most the easy cap), or of the day before or after it when it moves, whether or not a long run is
     planned that day: the limit goes by dates, so it always ends, and a rebuild applies it the same way. The
     long runs after it are not limited and step from the last normal week's long run as rule 3 says.

   What a limit takes off a long run is not made up, and it counts from the long run the week would have
   without rule 3's gap: a blocked date that leaves a week without its long run lowers the next long run, and
   when rule 7 holds or drops that long run anyway, the week's easy runs do not take what the gap took. A
   reduced week (deload, B race, taper) scales the peak long run as it would be without the gap, so when its
   long run falls under the easy minimum only because of the gap, rule 7 still cuts what it would have cut; within
   the last 21 days rule 3's limit on that long run is 0.80 x the peak long run without the gap, too. A
   session labelled long is never shorter than its week's easy runs: when a limit holds the long run under them,
   it is an easy run of the held km and the easy runs keep theirs (warning `b_race_capped`, "the long run is an
   easy run of ... km, 13 days before the run B race on ... (no longer than the week's easy runs)"), and the
   week counts as one with no long run due for the `long_cap` invariant. Before the
   1.2.0 live test a held long run sat beside longer easy runs; the live test's fix stopped the easy runs at the
   held km instead, so a 10K lost several km in each held build week (before the verifiers' review of 1.2.0).

   A rebuilt plan (rule 1) keeps its B races up to today from the stored version (`plan_preview` takes only
   B races after today), and its references (the peak long run so far, the last long run before the race)
   come from the stored weeks, never from the 8 weeks' longest run of the new snapshot.

   After a half-distance triathlon (`tri_half`) the first long run is also at most 0.75 x the last long run
   before the race (`long_after_of_last`; the longest run of the last 8 weeks before any), a ceiling in 100 m
   steps: 20.8 km before gives at most 15.6 km. Two fixed notes (server text, the session's `note`): that long
   run (by dates, as above: none when no long run is planned on its day) says "Run up to <its km> km only if your legs feel normal and your HRV is back in its usual range;
   otherwise run <lo>-<hi> km easy.", lo and hi being 0.65 and 0.75 x its km in whole km
   (`long_after_fallback_of_cap`; 15.6 km gives 10-12 km); the first run after the race says "Skip it if
   you're still sore." `tri_full` and `run` B races keep the limits above and get no notes.

   The km these limits take off are not made up by other days, and the weeks after still grow from the
   week's target (the cut is no shortfall). Overrides that would break a limit (`move`, `swap`,
   `long_run_day`) are refused with `b_window`; the 0.70 and 0.60 reference is the plan as built, so an
   override that shortens an earlier long run never tightens those limits. The 0.75 limit after a
   half-distance triathlon follows the plan as it is: shortening the long run before the race with an override
   is refused (`b_windows`) while the first long run after it would then be over 0.75 x it, so cap that one
   first. `b_windows` checks all of them.
8. Feasibility: `feasible`, `ambitious` or `unrealistic` from the weeks to race, the start km, the planned
   peak (the largest planned week, `summary.peak_km`, not its target), the longest planned long run and
   Garmin's prediction. The plan never grows faster to meet a goal;
   `corrected_goal_s` says what is in reach: with a goal, the fastest goal that passes every goal check (at
   most the distance's "goal at most" x LT speed and no more than 3% faster than Garmin's prediction), up to
   the whole minute, so never faster than the checks allow; without one, the realistic time a plan without a
   goal paces from (the slower of Garmin's prediction and the table's x LT time, up to the whole minute). Until
   the app test it was that realistic time with a goal too, slower than goals the checks pass: a 10K whose
   prediction was a whole minute had it as its corrected goal while a goal 30 s faster passed (a fictional
   prediction of 0:47:00 now corrects to 0:46:00). `plan_assess` and `plan_preview` answer it (and `corrected_goal`)
   only when a goal was given and is out of reach (`goal_vs_threshold`, `goal_vs_prediction` or
   `goal_unrealistic` failed), else null (1.2); a plan without a goal still takes its paces from it. A plan with no long run at all fails `long_run_km` (not
   feasible); a long run under the distance's minimum only warns.
9. Invariants: every rule above is checked again on the finished plan, from the placed sessions (the
   planned weeks and the long run the 2 km step counts from, recomputed by the check) (`growth_cap`, `no_makeup`,
   `deload_cadence`, `deload_depth`, `deload_lower` (a deload places less than the normal week before it, L1),
   `long_cap`, `long_step`, `peak_long_timing`, `easy_share`,
   `no_adjacent_hard`, `bands_match_roles`, `b_windows`, `a_taper`, `last_quality`, `rest_days`,
   `one_run_per_day`, `peak_ceiling`, `calendar_counted`, `long_said`: every normal or deload week holds a long
   run, or a warning dated in the week says why, `long_dropped`, `long_run_dropped`, `b_race_capped`, the load
   cap's `acwr_cut` that names the long run, a `calendar_long` of runs; a week too small for a long run by this rule, a B race, a blocked date, a long or hard
   calendar run or the athlete's own edit that week needs no word), plus `dto_valid` (upstream's workout checks pass on every workout
   JSON, and every step's values are sane: a distance of 1 m to 50 km or a time of 1 s to 6 h, repeats 1 to
   50 times, a pace target slower < faster within 1.5-7.0 m/s) and
   `cross_engine` (every session `get_daily_status` would call hard or long is one the plan marks so).
10. What-if: the goal 5 minutes faster and slower, and a long-run share of 0.35 and 0.45, each with its peak,
    long run, verdict and warnings, and the feasibility checks it fails that the base plan passes
    (`checks_failed`) and the other way round (`checks_passed`); in every sport (until the app test a variant
    could turn the verdict ambitious with nothing to say why: G2's `long_share_0.35` now names `long_run_km` and
    `peak_km`).
11. Blocked dates get no run and their volume is not made up: the run a blocked date would have had is
    dropped, and the other days keep their km: no easy run goes on a day the week without the blocked date
    leaves free, also one a quality slot became (rule 4) when the block moved the slot. Overrides only move or
    reduce load, and never put a run after
   the A race (`after_race`).

The same inputs and the same Garmin numbers give the same plan, byte for byte (`content_hash`).

### Rules 12 and 13

Every number is in `RULES`, and the numbers of rules 12 and 13 are echoed in the answer (`acwr.rules`,
`race_pacing.rules`).

12. Planned all-sport ACWR. Each day's load is its minutes x the sport's load per minute, measured on the
    recorded activities of the last 8 weeks (Garmin's training load over their duration). Days up to today
    count what was recorded; later days count the plan's runs (minutes from the pace bands, or from the
    recorded runs' mean speed without an LT speed) and the fixed calendar sessions (their estimated
    duration, else the sport's mean session); a fixed session today counts while nothing is recorded today.
    A B race counts its estimated duration x the all-sport load per minute: a full triathlon 750 minutes, a
    half 330, a run race a half marathon at the recorded runs' mean speed (120 minutes without one); these
    are `acwr.b_races` (date, kind, minutes, load). The A race is not counted. The ratio of a day is the
    load of the last 7 days over the load of the last 28 days / 4, like Garmin's acute and chronic load. The
    model is checked against Garmin's reported ratio today, 14 and 28 days ago (unrounded): when it is within 0.15 on at
    least 2 of those days, the ratio is enforced. The cap acts on every day after today and before the A race
    with a planned run in the 7 days ending on it (a cut of one lowers it; a B race day too); the day belongs
    to the week of the latest such run, and only that week is cut for it (a cut of an earlier week would only
    lower the chronic load of the days a week after it). While a day is above 1.3, the highest such day gets
    the best cut of its week, again and again: first a shorter session, the one whose cut is the largest share
    of its length (there is no order by role), from these: a quality session one rep shorter (marathon pace
    1 km; down to 1 threshold rep, 3 interval reps, 3 km of marathon pace), the long run 5% of the week's
    target shorter (not under 15 km, 0.6 x it as built, nor, in a normal week, the last normal week's long
    run; only while the plan is built, so the next long runs step from it), an easy run 5% shorter (not under
    the easy minimum), each only while the week keeps 80% of its time easy; then an easy run dropped (not the
    week's first run), only while the week keeps another one. In practice an easy run's 5% step is the
    largest share, so easy runs go down to the easy minimum first, then a quality rep or the long run's +2 km
    step. No cut takes a week under 0.6 x its target. A day still above 1.3 with no cut left is held: it is
    listed in `acwr.held`, on the invariant (`invariants.held`) and in the warning `acwr_floor`, which gives
    each held day's reason: the share of its 7-day load that is runs already planned in an earlier week
    (only the day's own week is cut for it) or a B race, and its own week's runs in those 7 days, none with a
    cut left. Keeping the long run at the last normal week's means more days can be held just above 1.3 after
    a gap (a trip): the plan keeps its long-run progression instead of resetting it. When the longest planned
    long run is under the distance's minimum (feasibility `long_run_km`) and the cap shortened a long run, the
    warning `long_run_acwr_cut` says so. `acwr_cut` says, per week, the km before and after and what each cut
    changed (for a session an override changed since, also what it is now: an easy run, a rest day, another
    date; `acwr.cuts` keeps the numbers as cut). A cut is not a shortfall: the next weeks grow from the km
    before it, and they are checked again. Load is never raised. When the model does not track Garmin, or
    there is no recorded load or Garmin ratio to compare, nothing is cut: `acwr.enforced` is false with the
    reason (warning `acwr_not_enforced`) and days above 1.3 only warn (`acwr_high`). Overrides that only
    reduce load (`easy`, `cap_km`, `cap_long`, `rest`, `cap_week_km`) never make the cap cut anything: the cap
    keeps counting the sessions they changed or removed as they were before (so easing a run, which lowers
    the chronic load of the weeks after it, changes nothing else; a run made easy is not "another easy run"
    for a drop) and never cuts those sessions, in run, ride and swim plans and the combined cap of a plan of
    several sports alike ([rules v7](#plan-rules-v7-the-fixes)). After an
    override that moves a session, the weeks are cut again where the edit raised a day's ratio.
    `acwr.planned_max` and `days_over` cover every day after today and before the A race on the plan as it
    is; `acwr.cap_max` is the highest ratio on the days the cap acts on, as the cap counts it. A day over 1.3
    with no planned session of the plan in the 7 days ending on it (the recorded load, the Garmin calendar's
    sessions or a B race's modelled load take the ratio there, so no cut lowers it) is not a day the cap acts on: the warning `acwr_unplanned` names each such day
    with its ratio. A day the cap acts on that passes 1.3 only on the plan as edited (the cap counts what a
    reduce-only edit changed or removed as it was built, and a smaller session lowers the chronic load of the
    days after it, so their ratio rises) is not cut for: the warning `acwr_edited` names each such day with
    both ratios ("2028-01-13 (1.35; 1.28 as built)"). So every day `days_over` counts is in `acwr.held`
    (warning `acwr_floor`), `acwr_unplanned` or `acwr_edited`, in run, ride and swim plans (a plan of several
    sports: `acwr.held` or `acwr_unplanned`; before the 1.2.0
    live test a swim plan gave `days_over` 2 with neither; before the owner's second live test a run plan with
    edits counted days in `days_over` that were in neither, and no warning said why). Each of
    `acwr.checks` gives the model's and Garmin's ratio, the gap and `signed_gap` (model minus Garmin); when
    the gap that decides enforcement (the 2nd smallest) is within 0.02 (`acwr.rules.marginal_band`) of the
    0.15 tolerance, the warning `acwr_marginal` says the switch is marginal (report only: enforcement is
    decided as above).
    Invariant `acwr_cap`: while enforced, every day the cap acts on is at or under 1.3 unless nothing of its
    week is left to cut for it (held: allowed, and listed in `invariants.held` with the days and ratios, so
    `ok` is never read as "every day under 1.3"); while not enforced, the invariant is not checked and is
    listed in `invariants.not_enforced` with the reason (never as passed).
13. Race pacing (with `course_id`): the course's climbs as `get_course_profile` finds them; each climb is run
    3% slower per 1% of its average grade, the rest of the course at one faster pace, so that the course
    takes the goal time (else Garmin's prediction) scaled to its length. `race_pacing.segments` gives each
    segment's km, kind, grade, pace, time (the times add up to the finish) and the clock at its end. A course
    more than 5% longer or shorter than the race warns `course_distance_mismatch`. No course or no goal:
    `race_pacing.missing`.

### Race distances

`race_distance` is `5k`, `10k`, `half`, `marathon` or `custom`. A custom race gives `distance_km` from 3 to
42.195 and follows the rules of the nearest preset: up to 7.5 km the 5K's, up to 15 km the 10K's, up to 30 km the
half's, else the marathon's (`RULES["custom_distance"]`). An ultra (above 42.195 km) is refused with a plain
text. Its race pace comes from Garmin's prediction nearest to its length (by distance ratio), converted by
Riegel's formula (t2 = t1 x (d2/d1)^1.06). The answer's `race` adds `distance_km` for a custom race, and
`race_pace` (the race pace) for a distance other than the marathon and the half, which answer it as
`marathon_pace` (its v3 name); since the app test `marathon_pace` is not answered beside `race_pace`. A race distance's own values replace the general ones in every rule (`RULES["by_distance"]`):

| Rule | 5K | 10K | half | marathon |
|---|---|---|---|---|
| Long run at most (`max_long_km`) | 16 km | 20 km | 24 km | 32 km |
| Long run time cap at the long band's slow edge (`long_max_s`) | 1:30 | 1:45 | 3:00 | 3:00 |
| Peak ceiling (`peak_ceiling`): max(x biggest week of 8, km0 + km) | 1.15 x, +12 km | 1.2 x, +15 km | 1.2 x, +18 km | 1.3 x, +25 km |
| Taper (`taper_weeks`, `taper_factor`, `race_week_factor`) | 1 taper week from 6 weeks, x0.80; race week x0.60 | as the 5K | 1 taper week from 10 weeks, x0.70; race week x0.45 | as the half |
| Last quality session before the race | 2 days | 2 days | 3 days | 3 days |
| No long run above 0.80 x the peak long run within (`late_long_days`) | 14 days | 14 days | 21 days | 21 days |
| Dose caps (threshold / intervals / marathon pace, of the week's km) | 10% / 10% / - | 12% / 8% / - | 10% / 8% / 20% | 10% / 8% / 20% |
| Race-pace sanity band (`mp_of_lt_sanity`, x LT speed) | 0.95-1.10 | 0.92-1.05 | 0.85-1.02 | 0.85-0.96 |
| Quality: base (first half, rest) | strides, threshold | strides, threshold | strides, threshold | strides, threshold |
| Quality: build | intervals + threshold | threshold + intervals | threshold + marathon pace, threshold + intervals in turn | as the half |
| Quality: peak | intervals + threshold | threshold + intervals | threshold + marathon pace | as the half |
| Quality: taper week | short intervals + short threshold | short threshold + short intervals | short marathon pace | as the half |
| Quality: race week | short intervals | short threshold | strides | strides |
| Feasibility: weeks, km0, peak km, longest long run | 4, 10, 20, 8 km | 5, 12, 25, 12 km | 6, 15, 30, 16 km | 8, 25, 50, 28 km |
| Feasibility: goal at most (x LT speed); a plan without a goal paces at most at (x LT speed) | 1.10; 1.04 | 1.05; 1.00 | 1.02; 0.97 | 0.95; 0.93 |
| Goal time accepted | 0:10:00-1:30:00 | 0:20:00-3:00:00 | 1:00:00-8:00:00 | 1:00:00-8:00:00 |
| `max_long_km` input | 6-32 | 8-32 | 10-32 | 10-32 |

- The long run's time cap (`long_max_s`) is read at the long band's slow edge as the answer shows it: the
  slower of 0.70 x LT and the band's own slow edge (the marathon prediction anchors the band, so it is often
  slower), in whole seconds per km. So km x the slow edge's pace is never over the cap, in a plan of runs and
  in the run planner of a plan of several sports (1.2.0 app test: a 10K's 17.7 km long run at 6:04/km took
  1:47, over its 1:45, while the cap read 0.70 x LT, 5:57/km; it is 17.3 km now).
- The quality kinds come from the distance's `quality_mix`; the marathon and half table is v3's. A short
  session (`<role>_short`) is a shorter one of that role: marathon pace at most 5 km, threshold in 1 km reps
  (at most 3), intervals in 400 m reps (3 to 6). A deload keeps the first kind (a base deload: the kind of the
  normal base week before it, [rules v7](#plan-rules-v7-the-fixes)), a B week none, and
  `quality_per_week` keeps the first ones (in race week: its hard kinds; with 0, strides instead).
- A 5K or 10K plan plans no marathon-pace session. Its `mp` band is the race pace, used by the race's own step;
  a goal slower than the sanity band's lower end keeps its own pace (it is not raised to the band, as a
  marathon's MP sessions are).
- Outside a marathon plan the `mp` band is named `race pace` in the structure text (`10.0 km race pace at
  4:32-4:40/km`; a half's marathon-pace sessions, role `mp`, run at the half's race pace, and their Garmin workout
  is named "Race pace", not "Marathon pace"); the role and the session keys keep `mp`. A race of the marathon's
  length keeps `mp`: the marathon and a custom race of 42.195 km (it plans as the marathon does; 1.2.0 app
  test: a 10K's race step said `mp`). A run that is not the A race (a triathlon's run
  leg, the runs beside a ride or swim race) runs that band at a standalone race's pace, not at the pace of the
  race the plan is for, so it is named by that distance: `half-marathon pace` (a 70.3), `10K pace` (an olympic,
  or the runs beside another sport's race), `5K pace` (a sprint), `standalone race pace` (custom legs),
  `standalone marathon pace` (a full); the Garmin workout takes the same name ("Half-marathon pace"), and so do
  `mp_below_band` and `mp_clamped` ("Standalone marathon pace sessions (not the triathlon's run pace) at
  ..."). Before the 1.2.0 release review a 70.3's taper session said `race pace` at the standalone half's band,
  about 1 min/km faster than the run its own `race_estimate` assumes off the bike; until the 1.2.0 live test a
  full's said `mp`, read as the triathlon's own marathon pace.
- A 5K or 10K without its own Garmin prediction takes the nearest prediction by Riegel's formula, as a custom
  race does (a half or marathon reads only its own).
- The load cap's long-run cut stops at the distance's smallest long run (feasibility's longest long run: 8 km
  for a 5K, 12 km for a 10K), at most the classifier's 15 km (the half and marathon keep 15 km).
- What-if: a 5K's, 10K's or custom race's goal variants are 5% of the goal faster and slower, rounded to 5 s
  (`goal_minus_5pct`, `goal_plus_5pct`); a marathon's and half's stay 5 minutes (`goal_minus_5min`,
  `goal_plus_5min`).
- A custom race's goal time is accepted from 2:00 to 18:00 per km times its km, never above 17:00:00.
- Every invariant reads the distance's own numbers (for example `a_taper` the 5K's x0.80 and x0.60,
  `last_quality` its 2 days).

### Long sessions held

A long session of any plan and sport the same, as the
answer shows it, in 6 or more normal weeks in a row (`RULES["long_held_weeks"]`; on the sport's own grid, a
deload, taper or B week between them neither breaking nor counting, a normal week without one breaking) has the
warning `long_held`, dated at those weeks, which names what holds it: the first fixed limit the session sits
at (at it or under it by less than its rounding: the race distance's or `max_long_km`'s longest long run, the
long run's time cap at the long-run pace, the longest recent run, ride or swim, the long ride's cap, twice a
triathlon's bike leg, the long swim's cap), else the week's volume when that is the same in all those weeks
(the peak ceiling or a triathlon's ramp: the long session is its share), else its share of weeks that grow by
less than the long session's step. For example G7: "the long run holds at 15.7 km in 6 normal weeks in a row
(weeks 1 to 7): the long run's 1:45 cap at the long-run pace (15.7 km)". The sessions do not change (G7-G16
gain the warning only, but for a triathlon's long run, below); before, a long run held for 9 normal weeks (G8)
said nothing.

### A bike A race

A plan for a bike A race (`sport` `bike`, step B of 1.2.0) schedules rides only (`plan_sports` `bike`, the
default for a bike race): a run or swim on the calendar stays a fixed session, as a TrainingPeaks workout does
in a run plan. The rules live in `ext/plan_bike.py` (`RULES`) and the planner in `ext/plan_ride/`; a run
plan never reaches them (`plan_engine.multisport`), so G1-G8 are unchanged byte for byte.

- **The event.** `distance_km` from 20 to 400, or the expected duration as `goal_time` (0:30:00 to 17:00:00);
  `race_distance` stays `custom` (`course_id` is for running races and is refused).
  With a distance and no goal time, the event's duration is the distance at the recorded rides' mean speed
  (their metres over their seconds), said in `assumptions`; with no ride that has a distance it is unknown
  (`event_duration` in `missing`, and the duration-based feasibility checks are skipped).
- **Volume in time.** A bike week is planned in seconds (shown as minutes, under each week's
  `sports.bike`: `target_min`, `planned_min`, `long_min`; the week's `target_km` and `planned_km` stay 0).
  The start is the average of the last 4 full weeks of riding (indoor and virtual rides count).
  The weekly growth, the deload cadence and depth, the taper and race-week factors are the run rules' (v3).
  A rider under 1 h a week starts at 1:30 a week and grows at most 30 min a week (warning `sport_new`). Peak ceiling: max(1.3 x the biggest week of 8, start + 3 h).
  As in the run rule 2, the calendar's share of a week's ride days (a blocked date, a ride of the calendar) and
  a leftover under one easy ride with a ride day still free are no shortfall, and the weeks never grow from
  under 0.78 x the start (`base_floor_of_km0`): before 1.2.0's app test a week 1 the calendar filled (one ride
  placed, far under its target) set every later week to its one long ride. A week whose ride days all hold a long
  or quality ride and still end short warns `volume_capped`. In a triathlon the preset's peak split may hold
  the ceiling lower: `peak_capped` then names the split.
- **The long ride.** At most max(0.45 of the week, the longest ride of 8 weeks, the event's expected duration
  up to 0.60 of the week (`long_event_share`)), from 1 h, growing at most
  20 min a week (so a rider whose longest ride is already past 0.45 of the week still builds toward the event),
  capped at 4 h for an event under
  100 km (or 3:30), 5 h under 150 km (or 5:30), else 6 h, and at `max_long_ride_min` (60 to 360) when given.
  No long ride above 0.80 of the peak long ride in the last 14 days. On `long_ride_day` (default Saturday);
  one that moves off it warns `long_moved` with the day it went to and why, as the run's does ("the long ride
  moved off its day to 2028-01-09: 2028-01-08 is blocked", "... is not open for a ride", "... is in a B race's
  window", "... is under 3 days before the race", else "the long ride moved off its day (2028-01-15) to
  2028-01-16 to keep hard days apart"; before the owner's second live test every move said "moved one day to
  keep hard days apart"). The event's part yields to one easy ride: when a long ride it raised leaves the week, beside its long and
  quality rides, a leftover under 45 min with a ride day still free, the long ride is shortened so one easy ride
  fits (never under max(0.45 of the week, the longest ride of 8 weeks)); a deload keeps its long ride, shorter
  by what one easy ride needs, while it stays longer than any easy ride (90 min); when that is under 45 min, the
  deload's shortened ride would be 90 min or less, or the week is a taper or race week, the long ride goes and
  easy rides fill the week, and a normal or deload week says so (`long_ride_dropped`, with the numbers: "week 4:
  the long ride (100 min) leaves 31 min of the week's 186 min, under one 45-minute easy ride, and shorter by
  that it would be no longer than an easy ride (90 min): easy rides instead"). So does a deload whose long ride
  the factor takes under 45 min, and a long ride the late-long limit takes under 45 min (owner's Claude-app
  test: a 70.3's deloads lost their long ride with no word). Before the 1.2.0 release
  review such a week held its long ride only and the leftover counted as ridden: a 1 h/week rider's normal
  weeks planned 30-45% under their target, with deloads bigger than the weeks around them. A long ride whose
  history floor was cut (a short triathlon's leg, the week's quality ride: below) yields the same way, down to
  0.45 of the week, when the leftover is over 10% of the week (`cut_long_yield_share`; 1.2.0 live test). In a
  triathlon week with no quality ride, a long ride held at that floor itself (the longest recent ride, under twice
  the leg) yields too, down to what the race's bike leg needs (its estimated duration, at most the preset's longest ride), so it never
  falls under that (`long_ride_shortened` "it gives way so one 45-minute easy ride fits beside it"); one the leg
  still needs is kept, and `volume_capped` says so ("the long ride (215 min, kept: an easy ride beside it would
  take it under the 360 min the race's bike leg needs)"); a long ride already under that need is held by the
  longest recent ride, and says that ("the long ride (60 min, kept: your longest ride of the last 8 weeks (60
  min), under the 200 min the race's bike leg needs)"). Before the owner's second live test a custom-leg
  triathlon with `bike_quality` 0 rode its one long ride every normal week, well under its target. A week with a
  quality ride keeps a long ride that built up to the floor (a 70.3's build would otherwise dip from it in the
  odd week whose leftover just reaches the 10%).
  A normal week whose long and quality rides still leave a leftover under one easy ride that is over 10% of
  the week (a long ride at its cap) counts it as ridden (rule 2) and says so: `volume_capped` "week 14: the
  rides stop at 265 of 305 min: the long ride (210 min) and 1 quality ride (55 min) leave 40 min, under one
  45-minute easy ride, so the week has no easy ride" (before the verifiers' review of 1.2.0 a 70.3's ramped
  build weeks rode more than 10% under target with no word). The threshold is `cut_long_yield_share` (0.10): a
  normal week whose rides end 10% or less under its target (a 300-minute week riding 270 minutes or more) says
  nothing; more than 10% under says why (`volume_capped`). So a full's build weeks a few percent under their target
  with no warning are by design.
- **Rides.** Easy rides 45 to 90 min (5-min steps); quality rides from a fixed library, a 15 min warm-up and
  a 10 min cool-down around: sweet spot (3 or 2 x 20/16/12 min at 88-94% FTP, 5 min easy between), threshold
  (2 x 20/15 min at 95-105%), intervals (5, 4 or 3 x 4 min at 106-120%, 4 min easy between). The work is capped
  at 11%, 9% and 7% of the week; a week too small for the full set gets the short one (2 x 10 min, 3 x 3 min of
  intervals; warning `quality_shortened`), and one too small for the long ride and a quality ride drops the
  quality ride (`quality_too_small`). Base: sweet spot, then sweet spot and threshold; build: sweet spot + threshold
  and threshold + intervals in turn; peak: threshold + sweet spot; taper: one short threshold ride; race week:
  short intervals, the last quality ride at least 3 days before the event. `bike_quality` 0, 1 or 2 a week
  (default 2; since rules v5, 1 on three ride days or fewer). At least 80% of the week's time is easy (warning `quality_dropped` when a quality ride gives way).
- **Targets (D1).** % FTP (Garmin's power zone target, id 2, in percent) when Garmin has a cycling FTP; else the
  watch's cycling heart-rate zones (heart-rate zone target, id 4: zone 2 easy and long, 3 sweet spot, 4
  threshold, 5 intervals; warning `bike_targets_hr`); else no target (warning `bike_no_targets`, `ftp` in
  `missing`). Absolute watts are never written (see [Garmin facts](#garmin-facts)).
- **Days.** `bike_days` (empty: `run_days`) minus `rest_days`; a rest day not given is never a ride day given
  (nor, in a plan that swims, a swim day: 1.2).
  One ride a day, no hard ride the day before or after another hard session (a fixed one included), the long
  ride counted as hard.
- **Load.** The planned-load cap is the run rules', with the rides' own load per minute (`load_per_min.bike`),
  else the all-sport rate (warning `load_rate_fallback`).
- **Invariants.** `growth_cap` (also: with 4 normal weeks or more, at least one places 0.9 x the start, or each
  normal week short of its target is a calendar week, a load-cap week or has a warning that says why:
  `volume_capped`, `acwr_cut`, `long_dropped`, ...; rule 2's credit, a leftover under one easy ride beside a free
  ride day, is no shortfall there, as the weeks after count it), `deload_cadence`, `deload_depth`, `long_cap`, `long_step`, `peak_long_timing`,
  `easy_share`, `peak_ceiling`, `no_adjacent_hard`, `bands_match_roles`, `a_taper`, `last_quality`, `rest_days`,
  `one_session_per_sport_per_day`, `max_sessions_per_day`, `slot_matches_sport`, `acwr_cap` and
  `calendar_counted` (run rule 6: a long ride of the calendar is the week's long ride, a hard one a quality ride),
  each on the ride numbers above, and `long_said` (every normal or deload week holds a long ride, or a warning
  dated in the week says why: `long_ride_dropped`, `long_dropped`, a B race's `b_race_capped`, the load cap's
  `acwr_cut`, a `calendar_long` of rides; a week whose long-ride target is under 45 min by rule 3 (a deload: the long ride it scales is), a B
  race, a blocked date, a long or hard calendar ride or the athlete's own edit that week needs no word).
- **Feasibility.** At least 6 weeks (fail); a start of at least 2 h a week, a longest planned ride of at least 0.6
  of the event (or the cap) and a peak week of at least 1.5 x the event (or the ceiling; a peak held at the
  ceiling counts each ride's 5-minute rounding as reached, as in a triathlon's ride) (warn).
  A bike goal time
  is not checked and has no corrected goal: it is the event's duration the long ride and the peak week are sized
  from, and the recorded mean ride speed (easy rides included) says too little about race speed to judge it.
- **plan_assess** answers `per_sport.bike`: the 8 weeks' ride minutes and rides, the 4-week average, the
  longest ride, the ride speed, the FTP, the target kind, the event's minutes, the long-ride cap and the
  projected peak week and long ride.
- **Tracking.** A ride is tracked like a run, paired with a ride (`status_common.match_completion_pairs`), and
  partial by its minutes only. An activity of the sport of another session planned that day is that session's,
  never another session's replacement. `plan_review_week` reviews the rides in minutes (step E, see
  [Weekly review and what-if in every sport](#weekly-review-and-what-if-in-every-sport)).

A run or swim beside the rides (`plan_sports` with more than one sport) is a plan of several sports
([Triathlon and plans of several sports](#triathlon-and-plans-of-several-sports)). The watch's display of a % FTP
step is not verified. B races and overrides: [B races and overrides in every
sport](#b-races-and-overrides-in-every-sport).

### A swim A race

A plan for a swim A race (`sport` `swim`, step C of 1.2.0) schedules swims only, in a pool or open water:
`distance_km` from 0.4 to 10 (`3.8`, `1500m` and `3.8km` are read alike), with `race_distance` left out or
`custom` (the plan echoes `custom` and `distance_m`). `ext/plan_swim/` holds the rules (`SWIM_RULES`, in `rules.py`); `plan_multi.build_multi` hands the plan there, and the
answer has the run plan's shape with metres in place of km. A run plan is unchanged by the swim inputs (G1-G8 are
byte for byte the same).

- **Weeks.** The weeks, phases, deloads, B weeks, taper and race week are the run plan's, with its growth (8% a
  week), deload (x0.78), taper (x0.70) and race-week (x0.45, pro rata) factors. Volume is metres a week, from
  every recorded swim of the last 4 full weeks (pool and open water). A swimmer under 2000 m a week starts at
  2000 m and grows by 500 m a week (warning `sport_new`). Peak ceiling: the larger of 1.3 x the biggest week of
  the last 8 and the start + 6 km, at most 4 x the race distance, never under the start (warning `peak_capped`,
  which names the term that holds first, with its number: "held at 6000 m: 4.0 x the 1500 m a supporting swim
  plans for; the larger of 1.3 x the biggest week of the last 8 (5000 m) and the start + 6000 m would be 11000
  m"; a triathlon's swim says "the 750 m swim leg"; until the app test the text listed both terms, then "at most
  4.0 x the race distance", which a 10K plan's reader took for the 10 km run). The calendar's share
  of the swim days, a leftover under the shortest swim with a swim day free and 0.78 x the start as the floor
  of the chain are the rides' (above); a week whose swim days the week layout gives to other sessions warns
  `volume_capped`, and `growth_cap` checks the build-up as the rides' does. Each week's answer
  carries `sports.swim` (`unit`, `target`, `planned`, `long`); its `target_km` and `planned_km` stay 0.
- **Long swim.** One continuous swim on `long_swim_day` (default Sunday; another swim day when it is not one:
  a `long_swim_day` given that is not a swim day warns `long_swim_day_not_a_swim_day`, the default Sunday that
  is not one is the assumption `long_swim_day`, "no long_swim_day given, and the default (sun) is not one of the
  swim days: the long swims go on another swim day"; before the owner's second live test the default warned as
  if the athlete had given it). A `long_swim_day` of `sun` given warns as any other given day, and the inputs
  echo lists it (before the verifier of final6 the inputs could not tell it from the default, so it got the
  assumption that said nothing was given).
  In a normal week at most the larger of 0.40 x the week and the longest swim of the last 8 weeks, the last
  normal week's long swim + 400 m, the race distance x 1.1, 4200 m and `max_long_swim_m` (1500-4200); never under
  1500 m (a smaller week has none). Within 14 days of the race no long swim above 0.80 x the peak one (judged
  on the day the long swim is swum: in a plan of several sports, its week layout's day; else the first of its
  days that is open, not blocked and not next to a hard swim).
- **Pool.** `pool_length` is `25m`, `50m` or `25yd`; the default is the most common pool length of the recent
  pool swims, else 25 m (assumption `pool_length`). A 25 yd pool's sets are in yards (`structure` says `yd`) and
  each step's `distance_m` is metres, a multiple of 22.86 m per 25 yd, as Garmin takes them (step `distance_yd`
  too).
- **Sessions** (`swim_days`, default Tuesday, Thursday, Saturday and Sunday minus the rest days; `swim_quality`
  0-2 quality swims a week, default 2). Every swim is at least 1200 m (a race week's openers at least 800 m) with a warm-up and a cool-down. The
  week's metres are split evenly over its other swims (the long one at its target), but no easy, technique or
  quality swim is longer than the long-swim cap (the race distance x 1.1, 4200 m and `max_long_swim_m`) or the
  longest swim of the last 8 weeks, whichever is longer, and at least 1500 m, as easy runs stop at their limit.
  In a week with a long swim, none is longer than that long swim either (rule 1 of the swims, owner decision
  for 1.2.0: the long swim is the week's longest swim), so the long swim's step (400 m a week) holds for every
  swim (1.2.0 re-review MS-5: a new full-distance triathlete got a 4100 m threshold swim beside a 2800 m long
  swim). Before the owner's decision a swimmer whose recent swims were longer kept them beside a shorter long
  swim (a fictional 1.5 km plan: 2400 m technique and threshold swims beside a 1600 m long swim). A week whose
  long swim is the calendar's (run rule 6) keeps the same cap at its long-swim target. What the long
  swim holds back would go to another easy swim on a free swim day (one swim a day, at most two sessions a day,
  not a rest day or in a B window, at least 1200 m), but the week's split already gives every free swim day a
  swim as long as its metres allow one of 1200 m, so a week that leaves a swim day free always holds back less
  than one more swim: those metres are not placed, and `volume_capped` says so with the numbers ("week 1: no swim
  is longer than 1600 m (the week's long swim is its longest swim), so the week ends at 4800 of 6400 m (3
  swims); the other 1600 m are not placed: no free swim day for another easy swim", or "...: under the shortest
  swim (1200 m)"), also within the rounding slack once they reach 100 m. When swim days the athlete gave are
  there but taken (a calendar swim, a B race, or in a plan of several sports the layout's long run or long
  ride), it names them instead: "...: no other swim day is open for another easy swim (the week's other
  sessions, a calendar swim or a B race take 2027-11-30)" (before the verifier of final6 it said "no free swim
  day" as if the athlete had given none). It costs a swimmer whose recent swims
  are much longer than the race's long swim (at most 1.1 x the race) real metres, most with few swim days: in a
  fuzz set of 4000 synthetic plans swim metres are 13% lower in all, a strong swimmer's week of two swim days
  ends at about a fifth of its target (3109 of 17200 m), and 116 of 2494 plans with swims lose more than half of
  their metres (the worst 71%). A plan with no swim race (a run or bike race with `plan_sports` holding `swim`)
  sizes its weekly ceiling for a 1500 m race (`MULTI_RULES` `support_swim_m`) and takes its long-swim cap from
  the athlete's history (L2): 1.1 x the longest swim of the last 8 weeks, at most 4200 m and `max_long_swim_m`,
  never under the 1500 m long-swim minimum. Every other swim is held at that cap too, so a week swims at most its
  swim days x the cap while its target keeps growing (`volume_capped` names the metres not placed). The weeks after still grow from the week's target (what the long swim holds back counts as placed for them), and the quality swims' dose caps
  are shares of the week's metres before the hold, never so large that the week's quality work at its caps
  leaves under 70% of what it swims easy (as shares of the held metres alone, a week of two swims of at most a
  1600 m long swim, 3200 m, had room for neither 6 x 100 threshold nor 8 x 50 intervals, and every quality swim
  of such a week became a technique swim). A deload whose long swim the factor takes under the 1500 m minimum,
  in a plan whose normal weeks hold long swims, swims a 1500 m long swim when the week holds at least twice that
  (3000 m) and ends 14 days or more before the race; else it says why (`long_swim_dropped`: "week 4: the
  deload's long swim (1200 m) is under the 1500 m long-swim minimum, and the week's 2000 m are under twice that:
  easy swims instead"). A long calendar swim in such a
  deload stands in for its long swim (`calendar_long`), as in a normal week, and the plan adds none. A week with no long swim of its
  own (a deload without one, a taper week, a week whose long swim found no day; not the race week's openers)
  stops at the last long swim, at the week's share of that week's target (never above it, never under 1500 m),
  and week 0 at the plan's first long swim (0.40 x the start volume, at most the long-swim cap), with
  `volume_capped` ("week 4: no swim is longer than 1500 m (the week has no long swim of its own, so its swims
  stop at the last long swim before it, scaled to this week's metres), ..."; reworded in rules v5); before, such a week kept its swims' sizes, so a deload
  swam more than the build weeks around it (a fictional 7000 m swimmer with a 1500 m race: 3 x 1800 m in the
  deload beside build weeks of 3 x 1600 m, 2 x 2300 m in week 0). A plan with no long swim at all (a sprint) keeps
  its swims' sizes. The load cap never cuts the long swim under the
  week's other swims nor under 1500 m, in a swim plan and in the combined cap of a plan of several sports (which
  cut a reduced week's 1500 m long swim to 900 m beside 1200-1500 m swims). With few swim days (a plan of several sports, a blocked day) the
  rest is not placed, and the week ends below its target (warning `volume_capped`; its quality swims' dose caps
  are then shares of the metres it holds), instead of one easy swim of up to three times the long swim; what
  only the week's long swim holds back still counts as placed for the weeks after (as a blocked day's share
  does), so a week of two swim days does not shrink every week after it. Rules v5 (1.2.2 review): so does what
  the longest-swim cap itself holds back in a week that leaves a swim day free, since that leftover is under
  the shortest swim (1200 m) and so no shortfall (rule 2); the next week grows from the week's target, and the
  swims reach the next swim. Before, a swimmer of 2000 to 2299 m a week, under two swims of 1200 m, was planned
  one swim cut at 1500 m, each week grew from that cut swim, and the whole plan stayed at 1 x 1500 m (2 x 1500 m
  for one of 3000 m), in a fitness plan and beside a race (now 2300, 2400, 2500 m: one swim, then two of
  1200 m). The swims as planned still step by a whole swim when the target reaches one more (3000 m in two
  swims, then 3600 or 4000 m in three), with the load cap (rule 12) over it as over every week. A week whose
  swim days each hold a swim already still counts as placed only what it swims. In a plan of several sports, a normal
  week whose other sessions take some of its swim days (at most two sessions a day, one of each sport) and that
  ends below its swim target says so too: `volume_capped` names the swim days taken ("swims on 1 of the week's 2
  swim days"). Any other normal week that swims under its target with no warning that says why gets
  `volume_capped` with the reason: a blocked date's share, a leftover under the shortest swim, every swim day
  blocked, or open swim days that each hold a swim already ("week 1: swims 0 of 2000 m: the blocked date(s) 2026-11-30 take their share
  (1000 m); the 1000 m left is under the shortest swim (1200 m), ..."). Before the 1.2.0 release review such
  weeks said nothing, and the swim `growth_cap` check failed a plan whose weeks never reached the start (no
  commit token). The `volume_capped` text gives the week's metres against its target and how many swims it holds
  ("week 14: no swim is longer than 1800 m (...), so the week ends at 1800 of 2300 m (1 swim)"): the metres
  placed (`sports.swim.planned`), with a blocked date's share named apart ("...; the blocked date(s) 2028-01-11
  take their share (1933 m)"). Before the owner's second live test that number counted the blocked share as
  placed (a fictional week "ended at 5433" of a week that swims 3500 m). Its longest swim and the metres "not
  placed" are the swims as built: a yard pool builds whole yard sets, so a 1600 m cap swims 1554 m (1700 yd) and
  the text says 1554 m and the target less what the week swims (until the app test it gave the cap and its
  arithmetic: G12 week 1 said "no swim is longer than 1600 m ... the other 200 m are not placed" beside 1554 m
  swims and 337 m not placed). The sets:

  | Role | Set | Pace target | RPE |
  |---|---|---|---|
  | easy | 4-8 x 200, 15 s rest (5-8 x 400 in a big swim: a main set that 8 x 200 and 300 more warm-up cannot hold) | none | 3-4 |
  | technique | 4-8 x 50 drill, then 100s easy, 15 s rest | none | 3-4 |
  | threshold | 8-15 x 100 at the threshold pace (0.98-1.02 x threshold speed), 15 s rest (10 s from 11 reps); 6-7 x 100 when the dose cap holds fewer than 8 | yes | 7 |
  | intervals | 8-12 x 100 (x 50 in a small week) at 1.03-1.08 x threshold speed, 20 s rest | yes | 8 |
  | long | warm-up, one continuous swim, cool-down; 1.5 km up to the race x 1.1 in all | none | 4-5 |

  The warm-up is 200-400 and the cool-down 100-200 by the swim's size, in every role (the long swim's too: its
  metres are the same, the continuous part is what the two leave). Before the 1.2.0 app test a long swim was one
  continuous swim, and an easy swim of 2300-2500 m was 4 x 400 (the metres of 8 x 200) as soon as its main set
  was 100 over 8 x 200.

  Quality kinds: base technique + threshold; build and peak threshold + intervals; taper week a short threshold
  set; race week a short interval set (8 x 50), the last at least 2 days before the race. A deload keeps the
  first kind, a B week none. With one quality swim a week (`swim_quality` 1, a triathlon's default) a normal
  build or peak week takes threshold and intervals in turn, as a plan of several sports rotates its one quality
  run; in a plan of several sports the turn moves on only in a week whose layout holds a quality swim (a swim
  taking turns with the run still alternates its kinds), and base weeks keep technique. An interval turn whose
  set the dose cap cannot hold (10%: 8 x 50 needs a 4000 m week) swims the threshold set (18%) instead, not a
  technique swim. Before the owner's second live test every build and peak week of a triathlon swam the same
  threshold set (G12's interval turn is week 6, G16's weeks 19 and 25). Dose caps: threshold work at most 18%
  and interval work 10% of the week's metres, easy swimming at least 70%. A set that does not fit falls back to technique or easy (warning
  `swim_quality_downgraded`), and so does a quality swim whose work would leave the week under 70% easy (its
  week's other swim day blocked or taken; the last quality swim first); a long swim or quality swim with no open day is dropped with a warning
  (`long_swim_dropped`, `swim_quality_dropped`; its detail names the week's swim days that hold a swim on the
  Garmin calendar, which the plan keeps and plans around: a calendar swim's day gets no planned swim). In a
  plan of several sports whose week layout gives the long swim no day, `long_swim_dropped` gives the layout's
  reason: with one swim day left after the rest days, "the swims have one day a week (sun), the swim days (tue,
  thu, sat, sun, the default) less the rest days (tue, thu, sat), and the week layout gives it to the long run on
  sun (one hard session a day); give swim_days with more days, or other rest_days, for a long swim"; with more,
  what the layout put on the swim days. Before the owner's second live test it blamed a hard swim, a blocked
  date or a B window the week did not have. Paces are given per 100 m (`pace_100m`, `/100 m` in the
  structure) in a metre pool. In a 25 yd pool, whose sets are in yards, the structure and the Garmin workout's
  text give them per 100 yd (`/100 yd`), and each paced step, the session and the race block carry `pace_100yd`
  (`race_pace_100yd`) beside `pace_100m`; the m/s targets Garmin takes are the same. Before the owner's second
  live test a yard pool's sets read "10 x (100 yd threshold at .../100 m)". The race step is in metres, the
  race's own unit, at its pace per 100 m, and in a yard pool per 100 yd beside it ("1500 m race at
  1:58-2:02/100 m (1:48-1:52/100 yd)"); until the app test a 1.5 km race in a 25 yd plan read "1640 yd race".
  The race block's `race_pace_100m` (and `race_pace_100yd`) is the pace the race step uses: the corrected goal's
  when the goal is out of reach, with the goal's own pace as `goal_pace_100m` (and `goal_pace_100yd`) beside it;
  until the app test it was the goal's pace, beside a race step at the corrected goal. The rest of this week (week 0) has easy swims only, on its open swim days: each the
  start volume shared over the open swim days of a week, but never longer than a week's long swim (0.40 x the
  start volume, at least 1200 m, and in a plan with long swims at most the long-swim cap, rule 1), as week 0's
  easy runs stay under the easy run's limits; with one open swim day
  the whole week's metres used to go into one easy swim the day after today, and its load broke the cap.
- **Race week.** The race week's swims are short openers on the days nearest the race: they go on its open swim
  days latest first (its interval set too, at least 2 days before the race), each at least 800 m (an easy swim of
  4-8 x 100 when 4 x 200 does not fit), so a 2300 m race week holds two swims, the last one or two days before
  the race. Before the 1.2.0 live test the week's swims went earliest first and each was at least 1200 m: a
  1.5 km race's week (G12) held one swim on its Monday and nothing for the days before the race. The review checks
  (`swim_session_min`) take the race week's 800 m openers; `cap_km` on one is refused (`min_size`, 1200 m),
  `rest` and `easy` work.
- **Threshold pace.** The median of the three fastest paces per 100 m (moving time) of the pool swims of at
  least 800 m in the last 8 weeks, x 0.97, rounded to the second (assumption `swim_threshold_estimated`). With
  fewer than two such swims `swim_threshold` is in `missing` and no session has a pace target (distance,
  structure and RPE only). `swim_threshold` (`M:SS` per 100 m) overrides the estimate. Open-water swims count
  toward the volume, not the pace. `start` gives `swim_m0`, `longest_swim_8w_m`, `swim_threshold`, its source and
  `pool`.
- **Hard days (D5).** A threshold, interval or long swim is never on the day before or after another hard or
  long swim: the plan's, a hard swim on the calendar, the A race. Runs and rides do not count against swims.
- **Load cap (rule 12).** A planned swim's load is its minutes (from the threshold pace, else the recent mean
  swim speed, else an assumed 2:23/100 m, named in the assumption `swim_speed_assumed`) x the swim load per minute from the activity list (else the all-sport rate, warning
  `load_rate_fallback`). The cap works as the run's: cuts take an easy swim shorter (not under 1500 m), a quality
  swim's easy part or one rep, the long swim, then drop an easy swim; never the week under 0.6 x its target. The
  cuts give `from_m` and `to_m`.
- **Feasibility.** At least 6 weeks; the start at least the race distance; a peak week of 2.5 x the race and a
  long swim of 0.8 x it; a goal time no faster than 1.03 x the threshold speed at 1500 m (1.00 x at 10 km). A
  goal faster than that gets a corrected goal: the race at that speed, up to the whole minute, as a run's (1.2;
  before the owner's live test of 1.2.0 an `unrealistic` swim goal came back with `corrected_goal` null). The
  race step then races at the corrected goal, not at the goal, and `goal_beyond_feasible` names both ("goal pace
  1:36/100 m is out of reach (faster than the goal check accepts, 1.03 x the threshold speed): the race step uses
  the corrected goal 0:30:00 (2:00/100 m)"), as a run goal out of reach does; before the owner's second live
  test the race step kept the goal's pace with no warning. A goal within reach keeps its pace (+-1.5%).
- **Invariants.** The run's set in metres: `growth_cap`, `no_makeup`, `deload_cadence`, `deload_depth`,
  `long_cap`, `long_step`, `peak_long_timing`, `easy_share` (with the dose caps), `peak_ceiling`,
  `no_adjacent_hard` (swims only), `bands_match_roles`, `b_windows`, `a_taper`, `last_quality`, `rest_days`,
  `one_session_per_sport_per_day`, `max_sessions_per_day` (2), `acwr_cap`, `calendar_counted` (run rule 6:
  a long swim of the calendar is the week's long swim, a hard one a threshold or interval swim) and `long_said`
  (every normal or deload week of a plan with long swims holds one, or a warning dated in the week says why, as
  the ride's).
- Not yet for swim plans: `easy_band_slowdown` and a course. The what-if runs and the weekly review (in metres)
  came in step E, see [Weekly review and what-if in every sport](#weekly-review-and-what-if-in-every-sport).
  Swims are tracked like runs, paired with a pool or open-water swim ([Tracking](#tracking)). B races and
  overrides: [B races and overrides in every sport](#b-races-and-overrides-in-every-sport).

### B races and overrides in every sport

Step E. A B race may be of any sport, and a bike or swim plan takes the coach critic's edits.

**B race kinds.** `b_races` items take `tri_full`, `tri_half`, `tri_olympic`, `tri_sprint`, `run`, `bike` or
`swim`. Each kind has its own window (the mini-taper days before it at 0.6 of a full day, the recovery days after
it at 0.5), long-session limit after it, and estimated minutes for the load cap (x the all-sport load per minute):

| Kind | Mini-taper days | Recovery days | First long session after it | Minutes |
|---|---|---|---|---|
| `tri_full` | 4 | 7 (and no long session for 10 days) | 0.60 x the peak | 750 |
| `tri_half` | 4 | 6 | 0.70 x the peak (and 0.75 x the last one before it) | 330 |
| `tri_olympic` | 4 | 4 | 0.75 x the peak | 165 |
| `tri_sprint` | 3 | 3 | 0.80 x the peak | 90 |
| `run` | 4 | 6 | 0.70 x the peak | a half marathon at the recent run speed, else 120 |
| `bike` | 3 | 4 | 0.75 x the peak | 180 (a race of about 3 h) |
| `swim` | 2 | 2 | 0.85 x the peak | 60 |

A run plan's warning `b_race_capped` names the B race that holds the long run and how ("6 days before the bike
B race on 2027-02-13", "the first long run after the run B race on ..."; 1.2.0 app test: "around a B race" beside
a swim B race, which shapes no run, read as the swim race's). The rides' do too, in a bike plan and in a plan of
several sports: the long ride's hold ("held at 125 min, 8 days before the olympic triathlon B race on
2028-04-23", "the first long ride after the ..."), a long ride too soon after a B race and the
window's 60 min easy rides each name the race and its date. The values are conservative defaults: a B race's input has no duration, so the recovery follows the kind's usual
length. The long session 5-13 days before a B race is at most 0.70 x the peak long session so far (rule 7): the
long ride before any B race the rides are planned around, the long run only before a B race that races a run (a
`run` B race or a triathlon). A `bike` B race holds no long run before it (owner decision for 1.2.0: the hold
protects the legs for a race's run); its other protections stay: no run on its day, only easy runs (and strides
on the mini-taper days) in its window, the hard-day spacing and the first long run after it.
The numbers of the kinds added in 1.2 are in `RULES` `b_recovery_days`, `b_race` and `b_race_v4` (their minutes
are kept out of `acwr.b_race_minutes`, so every plan's `acwr.rules` echo stays as it was).

**Which sports a B race shapes (D5).** A B race is planned around by the sports it shares a spacing group with:
runs and rides are one group, swims the other. A `run` or `bike` B race shapes the runs and rides, a `swim` B race
the swims, a triathlon all three. A B race that shapes none of the plan's sports (a swim race in a run or bike
plan, a run or bike race in a swim plan) is not planned around: warning `b_race_other_sport`, no window, no
session on its day and no load in the planned ratio (block its date with `blocked_dates` to keep that day free).
A triathlon plan reads each sport's windows with `plan_engine.windows_for`.

**A rebuilt bike or swim plan** keeps its B races up to today from the stored version, as a run plan does
(`plan_preview` takes only B races after today): its B weeks and windows stay, the answer's `b_races` lists
them, and the `inputs` echo holds the B races given (`plan_engine.with_history_b_races`). Its volume chain goes
on from the stored start and the stored weeks that ended by today (`plan_basis`: a swim plan's `v0_m` and each
week's `base_m`, a bike plan's `v0_s`, `v0_raw_s` and each week's `base_s`), so the current week keeps the
target its stored rides were planned for. Before (1.2.0 re-review TOOLS-2) a bike rebuild restarted its chain
from today's snapshot: rebuilt on its long-ride day, the stored long ride of today was judged against a smaller
target and the plan failed `growth_cap` or `long_cap` (no commit token on most Saturdays). A stored quality swim
reads its easy parts back as easy (a step with no pace target), so a rebuild after it counts the week's 80% easy
as the first build did (TOOLS-3: a rebuild on a Thursday to Saturday failed `easy_share`).

**In a bike plan** a B race the rides are planned around works as in a run plan: no ride on its day; inside its
window only easy rides, at most 60 min each (warning `b_race_capped`, the minutes not made up); a B week's ride
time is the window factors' share of the last normal week; the long ride 5-13 days before it at most 0.70 x the
peak long ride so far and the first one after it at most the kind's share (none within 10 days of a full-distance
triathlon). The bike invariants then include `b_windows` (only in a plan with a B race to plan around, so the
B-race-free plans' list of checks stays as it was). **In a swim plan** a B race's window holds no long or quality
swim and no swim on its day, as before, and an easy swim on a window day takes the day's factor of a full day's
swim, as a run plan's easy days do (mini-taper 0.6, recovery 0.5, relative to the week's other swims; never under
the shortest swim, 1200 m, the other swims sharing the rest). In a week held at the longest swim (`volume_capped`)
the window day keeps its share of the capped full day's swim, and the warning names it ("the easy swim(s) on
2028-02-19, in a B race's window, take their share of a full day's swim"). Before the owner's second live test the
week's metres were split evenly, so the day before a B race got the week's largest easy swim.

**Overrides in a bike or swim plan** (`ext/plan_sport_overrides.py`). The same kinds as a run plan's, with the
same promise: an edit only moves a session within its week or reduces one, and an edit that breaks a rule the
plan kept is undone and refused with that rule.

| kind | fields | in a bike or swim plan |
|---|---|---|
| `move` | `key`, `date` | moves a ride or swim to another day of its week |
| `swap` | `date`, `date_b` | swaps the sport's sessions of two days of one week |
| `rest` | `date` | drops that day's ride or swim |
| `easy` | `key` or `date` | a quality or long session becomes an easy one, no longer (a ride at most 90 min) |
| `cap_km` | `key` or `date`, `minutes` or `m` | shortens an easy or long ride (a swim: also a technique swim) |
| `cap_long` | `date` (or `key`), `minutes` or `m` | shortens that day's long ride or swim |
| `cap_week_km` | `week_start`, `minutes` or `m` | lowers a week's ride minutes or swim metres: easy sessions first (the longest first; one that would go under the shortest session is dropped), then the long one, then the quality ones from the last |
| `long_run_day` | `week_start`, `weekday` | moves that week's long ride or swim (an easy session there takes its day) |

- **Units.** A bike plan's caps take `minutes`, a swim plan's `m` (metres); `km` there is refused (`unit`), as
  `minutes` or `m` in a run plan (`not_for_sport`). An edit that takes no size (`easy`, `rest`, `swap`, `move`)
  given the plan's own unit applies, and the unit sizes nothing (as `km` on a run plan's `easy`); in a plan of
  several sports that unit names the sport (`easy {date, minutes}` is the ride's). Until the app test a bike or
  swim planner refused it as `unit` with no limit, so `easy` with `minutes` and no sport was refused in a
  triathlon; another sport's unit is still `unit`, with the unit the plan takes as the limit.
- **sport** (optional, `run`, `bike` or `swim`): the sport the edit is for; one the plan does not schedule is
  refused (`not_for_sport`).
- **Refusals.** `raises_load` (a cap above what is planned), `min_size` (under 45 min for a ride, 1200 m for a
  swim), `not_long`, `cap_km_role`, `already_easy`, `unknown_session`, `unknown_week`, `no_session_that_day`,
  `race_day`, `race_session` (the edit names the A race or a B race, by its key or its day: "the A race and the B
  races cannot be edited"), `past_day`, `not_a_ride_day` or `not_a_swim_day` (a rest day, a blocked date, a B race
  day, the race day or a day with a fixed session of the sport), `move_within_week`,
  `one_session_per_sport_per_day` (the day already holds one of the plan's sessions of the sport: `swap` exchanges
  two days' sessions), `max_sessions_per_day` (the calendar holds two sessions that day), and any invariant the
  edit would newly break. In a plan of several sports a day that holds another sport's session is refused by the
  plan-wide rule it breaks (`one_hard_per_day`, `max_sessions_per_day`, `no_adjacent_hard`), never as
  `not_a_ride_day` or `not_a_swim_day` (before the 1.2.0 live test a long swim moved to a swim day with a
  threshold run said `not_a_swim_day`).
- **As built.** The rules that compare a week with the weeks before it (`growth_cap`, `no_makeup`,
  `deload_depth`, `deload_cadence`, `a_taper`, `long_cap`, `long_step`, `easy_share`, `peak_ceiling`,
  `peak_long_timing`, `b_windows` and `acwr_cap`) count a session a reduce-only edit changed or dropped as it was
  built, as the run plan's do: shortening a ride never fails the next week's growth. What such an edit does to
  them on the plan as it now is becomes the warning `override_relaxed` (as for a run, below: once on the final
  plan, its `dates` the edited week). After a move the load cap cuts again where the move raised the planned ratio
  (only ever cuts).

### Triathlon and plans of several sports

A triathlon A race (`sport` `tri`; the tools also take `triathlon`) and any race that schedules more than one
sport (`plan_sports` lists them, with the race's own sport, for example a half marathon with `run,bike`) are built
by the coordinator in `ext/plan_multi/` (`build_combined`; the rules in `MULTI_RULES` and `ext/plan_tri.py`).
`plan_sports` without the race's own sport is refused; a sport left out of `plan_sports` is not planned, and its
sessions on the Garmin calendar stay fixed sessions the plan works around. A supporting sport (planned, but not
the race's) is sized for a race of its own (`MULTI_RULES`): a 10K for the runs, 60 km for the rides and 1500 m for
the swims (its weekly ceiling: at most 4.0 x 1500 m). A supporting swim's long swim is capped from the athlete's
history instead (L2, best practice: a run or bike race gives the swims no race to size them for): 1.1 x the
longest swim of the last 8 weeks, at most 4200 m and `max_long_swim_m`, and never under the 1500 m long-swim
minimum (a swimmer whose longest recent swim is 1800 m gets long swims of up to 1980 m, 1900 m in whole 100 m;
one with no long swim recently 1500 m). By rule 1 of the swims every other swim of its weeks is held at that cap
too. `long_held` names the cap with its terms. A plan of one sport never goes
through the coordinator: G1-G12 are byte for byte the same.

**Inputs.** A triathlon takes `tri_preset` (`sprint`, `olympic`, `70.3`, `full`) or `legs` (`swim,bike,run` in km,
one of the two); `race_distance` echoes the preset, or `custom` for legs. `plan_sports` defaults to all three.
`brick_day` (default: the long-ride day), `long_ride_day`, `bike_days`, `bike_quality`, `swim_days`,
`long_swim_day`, `swim_quality`, `quality_per_week` (the runs), `run_days`, `rest_days` and `blocked_dates` all
apply, and so do `b_races` and `overrides` (1.2, below). Refused in a plan of several sports: `course_id` and
`easy_band_slowdown`; `tri_preset`, `legs` and `brick_day` are refused outside a triathlon. When `rest_days` is
not given, the rest days are the days in none of the plan's day lists: the days that are not `run_days` (Monday
and Friday when neither is given), less `bike_days` and the swim days (`swim_days`, else the swims' default
Tuesday, Thursday, Saturday and Sunday; those defaults only while a rest day remains, or when the swims would
otherwise have no day: `run_days` `mon-fri` alone keeps Saturday and Sunday as rest days, the swims on Tuesday and
Thursday, as before the live test). So `run_days` `tue,thu,sat,sun` with `swim_days` `mon,wed,fri` plans
every day (before the owner's live test of 1.2.0 the swim days stayed rest days and the plan failed with "no swim
day is left once the rest days are taken out", about rest days the athlete never gave). A sport with no day left
once the rest days are taken out is refused with the arguments named: `no swim day is left once the rest days are
taken out: every day of swim_days (mon, wed, fri) is in rest_days (mon, wed, fri); give other swim_days or
rest_days` (a list not given says the default it fell back to).

| Preset | Legs (swim / bike / run) | Time share (swim / bike / run) | Peak hours a week | Longest ride | Weeks at least |
|---|---|---|---|---|---|
| sprint | 750 m / 20 km / 5 km | 20 / 45 / 35% | 7 | 4 h | 6 |
| olympic | 1.5 km / 40 km / 10 km | 20 / 45 / 35% | 9 | 4 h | 8 |
| 70.3 | 1.9 km / 90 km / 21.1 km | 15 / 50 / 35% | 11 | 5 h | 12 |
| full | 3.8 km / 180 km / 42.2 km | 15 / 55 / 30% | 14 | 6 h | 16 |

- **Custom legs:** accepted swim 0.2-5 km, bike 5-200 km, run 1-42.2 km. A custom race follows the preset nearest
  to its estimated race time, by time ratio (assumption `tri_preset`). Each sport's planner follows at least its
  shortest race: a swim leg under 400 m as 400 m, a bike leg under 20 km as 20 km, a run leg under 3 km as 3 km
  (the race session keeps the legs given).
- **Race-time estimate** (assumption `race_estimate`, with the minutes): each leg at the athlete's recent swim
  pace, ride speed and run speed, plus transitions. A missing value takes a fallback: swim 2:10 per 100 m, bike
  28.8 km/h, run 5:45 per km, transitions 5 minutes. The assumption names every speed it used and where it came
  from ("the race takes about 1:33:11: swim 2:00/100 m, bike 27.0 km/h and run 5:45/km from the recent
  activities; transitions 5 min assumed"; before the 1.2.0 app test it said "with assumed speeds (transitions 5
  min)" and named no speed). Brick runs whose km come from the fallback jog pace (no lactate threshold speed,
  so no easy band) add the assumption `brick_pace_assumed` with that pace (6:40/km).
- **Weeks.** One week grid for every sport (the run plan's weeks, phases, deloads, taper and race week). Each
  sport's weekly volume follows its own planner (runs in km, rides in minutes, swims in metres) through the
  shared weekly-volume chain (`plan_engine.assign_targets_for`): its growth, deloads, taper and long-session
  steps. In a triathlon each sport's peak is at most its share of the preset's peak hours (`plan_tri.split_peak`:
  the smaller of the preset's hours and the all-sport history x 1.3, then each sport's share, at most its own
  history x 1.3; when that holds the run's ceiling at the start and later normal weeks target less, since they
  grow from earlier weeks that ended short of their target with every easy run at the easy cap on the run days
  the week layout leaves, `peak_capped` names those weeks and how low they go). Each sport's weekly target
  ramps from its start to that peak (`MultiLayout.week_ceiling`): the k-th of the K normal weeks up to the
  first normal week of the peak phase may reach start + (peak - start) x k / K, still growing at most 10% a
  week and never under the last normal week (a rebuild ramps over the whole grid, its past weeks included).
  `peak_capped` is dated at the first normal week whose ramped target is the peak (a peak no week reaches
  holds nothing and says nothing).
  When the athlete's recent weeks (each planned sport's mean over its last 4 weeks, in hours) are already at
  the preset's peak week or over it, the plan is held by the preset and `peak_capped` says so ("a peak week no
  bigger than your recent weeks, about X h of the planned sports"). The long ride and long run follow the
  ramped weeks; a sport whose longest long session of the normal weeks is under 0.8 x what its leg needs
  (`long_of_race_warn`; the ride: the leg's estimated duration, at most the preset's longest ride; the swim:
  the leg, at most 4200 m; the run: the leg, at most the run planner's longest run), or under the sport's own
  feasibility limit for the leg when that is the higher (the ride: 0.6 x the leg's estimated duration; the
  swim: 0.8 x the leg; the run: the smallest long run of the leg's distance, 28 km for a full's marathon), warns
  `long_short_of_race` with the limits that held it (`plan_multi.tri_long_limit`; the feasibility's long checks
  read the same limit, so a failed `long_run_km`, `long_ride_min` or `long_swim_m` always has the warning
  naming its sport, and the reverse) (a plan with no normal week left to plan, such as a sprint
  10 days out, does not: the feasibility's weeks check says what is short there). Until the 1.2.0 live test a triathlete under the preset's
  peak hours reached every peak within the first weeks (10% a week) and then planned identical base, build and
  peak weeks for months (a 70.3's ride time flat after its first weeks, a full's long ride flat for months),
  and a full whose longest swim was about half its 3.8 km leg said nothing. A sport with no history starts
  at its start volume (warning `sport_new`; a new runner at 15 km a week). A run quality session shorter than
  the easy run its day would hold is no shortfall the weeks after grow from (`plan_engine.quality_credit`, the
  run's form of the rides' and swims' credit): in a normal week of a plan of several sports whose easy runs all
  stop at the easy cap, the sum of (easy cap - quality run) over its quality runs, at most what the week ends
  short, counts as placed for the next weeks' growth; deloads, the taper and the race week still scale the km
  placed. Before the 1.2.0 release review each such week lowered the chain again: a fictional 40 km a week
  sprint triathlete's targets fell to 34.0 km (now 37.5 km, what its three run days hold with easy runs). What a
  week loses to the calendar's sessions is credit as in a plan of runs alone (rule 2): the run planner's dry runs
  of the week (what it would place without its calendar items, and the clean week rule 2's floor reads) see the
  week layout's days with no calendar session on them (`plan_multi.MultiLayout.without_calendar`; the B races
  still count). Before the owner's live test of 1.2.0 they still saw the calendar there, so a week 1 the
  calendar filled set every later run target: a 10K with swims targeted far fewer km than the same 10K's
  runs alone for the whole plan. A ride is at most the preset's longest ride (3 h for a ride beside a run or swim race).
  A triathlon's long run: its history floor (rule 3's longest run of
  the last 8 weeks) is at most what the race's run leg needs (`Context.long_need`: the leg, at least the
  smallest long run of its distance, `min_long_km`, at most `max_long_m` and the long run's 3-hour cap at the
  long-run pace: a sprint's 5 km leg 8 km, an olympic's 12 km, a 70.3's 21.1 km, a full's 30-32 km), the long
  run steps from there (or from 0.55 x the week, when lower) by rule 3's 2 km, and it is never over
  max(`long_share`, 0.55) x the week's km (`tri_long_share_max`). Before, a 70.3 triathlete whose longest recent
  run was over the leg ran that run every normal week of the plan (24 km, the half's cap, at up to 0.76 of
  28-35 km run weeks; a fictional athlete in `test_plan_shape.LongSessionsBuild`); now 17.9 km builds to 21.1 km
  at 0.55 of the week or less. The cap reads the week's target: a week that places fewer runs than its km need
  (its other days hold two sessions of the other sports, a calendar session or a rest day) and so has its long
  run over 0.55 of the km it placed says so (`long_run_share`, with those weeks' long runs and km). A run race
  with rides or swims keeps the runs-only plan's long runs. The long ride already worked this way (below:
  `history_floor` at most twice the leg, the event's part, the 20-minute step).
  In a plan of several sports the longest recent ride is the long ride's floor (`history_floor`) only up to
  what leaves the week its quality rides (the week's ride time less their minutes, as the week layout gives the
  bike quality slots), and in a triathlon only up to twice the bike leg's estimated duration
  (`tri_long_ride_of_leg`: a sprint's 20 km leg about 1.5 h, an olympic's 40 km about 3 h; a 70.3's and a
  full's are over their caps, so they keep it); 0.45 of the week and the event's part still hold. A normal week
  whose long ride that holds under the longest recent ride warns `long_ride_shortened` with the weeks and the
  reason; the leg's bound is the floor's, not the long ride's, so the text says so and gives those weeks' long
  rides when they take more from their share of the week ("the 20 km bike leg takes about 44 min, so the long
  ride's floor is at most 2 x that (89 min), not your longest ride; the long ride then takes its share of the
  week (100 min)", G13; before the owner's second live test it said the long ride "needs at most" 89 min
  beside 100-min long rides). Until the 1.2.0 live test a sprint or olympic triathlete whose longest recent ride
  took most of the week rode that one ride every normal week (four easy rides in a deload) and no quality ride in the whole
  plan (`quality_too_small` every week). A sprint's
  long-swim cap is under the long-swim minimum, so its plan has no long swim.
- **Quality sessions.** The defaults are one quality session per sport per week in a triathlon (beside another
  race: two for the race's own sport, one for each other). A brick week keeps one run quality session when a
  layout fits it (one hard session a day, D5, nothing hard the day before or after the brick); when none fits,
  the defaulted run count steps down as below and the brick run off the long ride stands for it (warning
  `brick_run_quality` with the weeks, instead of `quality_reduced`); a quality run and a quality swim that do not
  both fit take turns week by week (Week layout, below). Until the 1.2.0 app test a brick week never
  planned a run quality session, and a real 70.3 had 13 weeks without a hard run. With one quality run a week
  (`rotate_one_quality`, every plan of several sports), the normal build and peak weeks whose layout holds a
  quality run take the phase's threshold and interval kinds in turn (marathon pace stays out); before the 1.2.0
  live test a 70.3's run did the same threshold session every week of its build and peak. When a week's sessions do not fit (below), a defaulted count steps down: the fewest
  sessions fewer first, and among as few, swim, then run, then bike (warning `quality_reduced`, with the weeks).
  Beside another race the race's own sport steps down last: the supporting sports' defaulted quality sessions go
  first, then their long sessions (warning `long_dropped`), and only then the race's own (below). The race's own
  sport takes the taper week's quality sessions as it would alone (every other week that is not a normal one
  plans at most one quality session per sport, and a supporting sport none in the A race week: before the 1.2.0
  release review a half with rides got its only quality ride of the plan, 3 x 3 min at 106-120% FTP, three days
  before the race). A run week whose quality kinds hold no hard session (a base week's strides, which the run
  planner lays on any free day) takes no run quality slot in the layout, whether the count was given or
  defaulted: before the 1.2.0 release review a 70.3 with `quality_per_week=1` given and a full calendar in week 1
  dropped its long ride, long run and long swim to keep that slot, where the default kept the long ride and swim.
  A count the athlete gave never changes (rules v5: but a supporting sport's given count steps down before
  the race's own sport has no quality session left, see Plan rules v5): if it does not fit, the
  plan fails with `no_week_layout`. That holds for a count equal to a sport-alone default too (1.2.0 review F5):
  `quality_per_week=2` or `swim_quality=2` given to `plan_assess` or `plan_preview` is recorded in the inputs as
  `quality_given` (the sports whose count was given, echoed only when not empty) and kept; before, it read as
  "not given" and stepped down to the coordinator's default. A plan of one sport has no `quality_given`.
  `bike_quality` given is recorded there too (`quality_given` takes run, bike and swim; bike only with
  `bike_quality`). The layout keeps a given count's days, but a sport's planner may still find a week too small
  for the session (a ride's `quality_too_small`, a swim's dose cap in `swim_quality_downgraded`); each week says
  so, and the plan warns `quality_not_kept` once per sport given, with the normal weeks that plan fewer of its
  quality sessions than the layout gave them ("no normal week keeps it" when none does), and why, from those
  weeks' own warnings: "the week is too small for the session", "has no open day for it" (a swim's
  `swim_quality_dropped` with no open swim day, a ride's `quality_dropped` with no layout day), "would have under
  80% of its time easy with it" or "keeps its hard days apart" (`q1_to_strides`), joined by "or" when the weeks
  differ. Until the app test it always said "too small", beside a week whose calendar swims took the open swim
  days. Until the 1.2.0 live
  test `bike_quality` was never recorded, and a sprint given `swim_quality=1` and `bike_quality=1` planned no quality swim or
  ride in the whole plan with nothing but the week-by-week warnings to say so.
- **Week layout** (`plan_tri.week_layout_candidates`, each week with the previous week's last-day hard sessions
  as fixed on day -1): the long ride first on Saturday (or `long_ride_day`, or `brick_day` in a brick week), then
  on any day; the brick on the long ride's day; the long run (Sunday first), the long swim, then the bike, run
  and swim quality sessions. A long day the athlete gave (`long_ride_day`, `brick_day`, `long_run_day`,
  `long_swim_day`) holds until no layout fits with it: the last attempt searches every long day, given ones
  included, before a long session drops (warning `long_day_moved`, with the weeks). Every layout keeps these
  rules:
  - no session on a rest day or a day its sport isn't allowed, and no long or quality slot on a blocked date. A
    week with blocked dates may step down any quality count there (a given one last) and drop a long session
    (warnings `quality_reduced` and `long_dropped`, "week(s) with blocked dates"; a week where every day of a
    sport is blocked: "every run day of the week is a blocked date"). Until the 1.2.0 release review
    the layout did not know the blocked dates: a slot laid on one was left out by its sport's planner with no
    warning, so one blocked day on a triathlon's run or bike quality day failed `quality_said` and the plan had no
    commit token. A layout quality day a sport's planner still cannot take (under the last-quality gap before
    the race, or no longer open to it) warns `quality_dropped` with the day and the reason, and a quality swim a
    week too small for it beside the long swim warns `swim_quality_dropped`;
  - at most 2 sessions a day and one per sport (a brick run counts as the run), calendar sessions included.
    The easy rides, placed before the runs, take first a ride day where they leave the runs room for an easy
    run (a day that holds a run session already, or nothing else), then the days not next to a hard day: before
    the re-review of the owner's second live test the easy ride a triathlon's long ride gave way to (below)
    took a Wednesday that held the quality swim, beside a Sunday holding only the long run, and the runs lost
    their Wednesday easy run every normal week (their easy runs stopped at the easy cap). A week whose rides
    need more 45-minute easy rides than it has such days rides fewer, longer ones there instead (the same
    minutes, split in 5-minute steps, at most 90 min a ride; not when a ride would fall in a B race's window,
    where easy rides stop at 60 min): before the final review G15 put its third 45-minute easy ride on a run's
    day in 14 normal weeks, and their runs stopped at the easy cap (37.0-41.5 km for targets of about 41 km;
    now 40.8-43.7 km, with 2 easy rides of 65-90 min instead of 3 of 45-60 min). Each longer ride keeps the
    floor of the 45-minute rides it stands for (two rides for three: at least 70 min), so the combined load cap
    cuts no more of the rides than it could before: without that floor the cap shortened them to 45 min, and
    fuzzed plans lost up to 7% of their rides; with it, rides gain 0.08% over 4000 fuzzed plans and no plan
    loses more than 1% (the load moves within a week, so a cap can fall on other days);
  - at most one hard or long session a day (a brick's ride and run count as one), with one exception
    (`plan_tri.WeekSpec.swim_share`): when no layout fits otherwise, before a session steps down or drops, a long
    swim may share its day with one bike or run quality session (an aerobic swim and a land session of the other
    D5 group, the day's two sessions), never with a long ride or run, a brick, a quality swim or a hard calendar
    session;
  - D5: hard or long run and bike days are never adjacent, and hard or long swims are never adjacent to each
    other;
  - no hard session the day before or after a brick;
  - at most 2 days in a row hold a hard or long session of any sport (the rule called D-hard below;
    `MULTI_RULES` `max_hard_days_in_a_row`, `plan_tri.WeekSpec.max_hard_run`): D5 alone let a land day and a
    water day alternate, so a full's quality ride Tuesday, long swim Wednesday and threshold run Thursday, then
    the weekend's long ride and long run, were five hard days, three of them in a row. A day of `swim_share` is
    one such day; the calendar's hard sessions, the race and the B races count, and so do the two days on each
    side of the week (the week before's Saturday and Sunday as laid out, the calendar after it). The weekend pair
    is two such days, so the day before the long ride and the day after the long run hold no hard session of any
    sport. It binds the search as the rules above do: a defaulted quality count steps down for it (warning
    `quality_reduced`), and in a week with calendar sessions two of three long sessions drop before all of them.
    Only a week no layout fits even so is laid out with 3 days in a row, then without the limit, and the warning
    `hard_days_relaxed` names each run of days ("N time(s) more than 2 days in a row hold a hard or long session
    (first to last; ...)"); never `no_week_layout` for it. When a week has no layout at all after the week before
    was laid out under the limit (a deload's long swim on Sunday, to keep Monday off the weekend pair, left the next
    week's long swim, whose only day was Monday, none), the week before is laid out again without it, then every
    week before (`lay_out_weeks`), so the limit never fails a plan the weeks fit without it;
  - the one exception, in a triathlon only (`plan_tri.WeekSpec.long_pair`): the long ride, with the brick when
    the brick is on the long ride's day, and the long run may be on adjacent days, the triathlete's weekend
    block (a big ride, then a long run on tired legs, as most triathlon plans put them). Only in that order: the
    long run on the day after the long ride, never the day before it (a long run, then a long ride with its brick
    run the next day, is two days of running load in a row; the layout, the overrides and the invariant
    `no_adjacent_hard` all refuse it), unless the athlete chose those days: a `long_run_day` the day before the
    `long_ride_day` (or the `brick_day` in a brick week) they gave keeps the long run there and the long ride the
    day after (`plan_tri.WeekSpec.run_ride_pair`, warning `long_run_before_ride`, with the weeks; 1.2.0 re-review
    MS-3: long run Saturday and a group ride Sunday failed `no_week_layout` once the pair became one-way). Each
    of the two days
    holds that long session as its only hard one; a quality session, a long swim, a brick on a day of its own
    and a hard calendar session keep D5 and the brick rule, and the day before the long ride and the day after
    the long run stay free of hard land sessions.

  So with the defaults (rest days Monday and Friday, the long ride Saturday, the long run Sunday) a triathlon
  week is: the long ride Saturday (with the brick run in build and peak weeks), the long run Sunday, the quality
  ride Tuesday, the quality run Thursday, and the quality swim on a swim day with no hard session (else it steps
  down, warning `quality_reduced`). With a long swim (olympic, 70.3 and full) and the default swim days (Tuesday,
  Thursday and the weekend) the long swim goes Tuesday with the quality ride (`swim_share`) and the quality swim
  steps down; before that exception the long swim took Tuesday or Thursday and the quality run stepped down in
  every week that was not a brick week (a 70.3 or full had no quality run at all). A brick week keeps its quality
  run on Thursday when the quality swim does not need it. Such a week holds the quality run or the quality swim,
  not both: Tuesday holds the long swim and the quality ride, Thursday one hard session, Saturday the brick and
  Sunday the long run; Wednesday is no swim day and lies between the two land quality days, and Friday is a rest
  day. A layout that holds both is always taken first: a quality swim may share its day with an easy run or ride
  (a hard swim counts only against other swims, D5, and one hard session a day holds), but with the weekend pair
  Tuesday to Thursday hold two hard days at most (D-hard), so with Wednesday as a swim day a sprint's week holds
  the quality ride and one of the other two (before D-hard it kept all three, Tuesday to Thursday, every week;
  a week too small for one still plans it easy, with its warning and `quality_not_kept` when the count was
  given). A full swimming Wednesday, Friday and Sunday (Monday, a swim day too, its rest day; golden G15) has
  its long swim Wednesday, the one day it fits, and so the quality ride alone beside it: its plan holds no quality run or
  swim (warnings `quality_reduced` and `brick_run_quality`), where it held Tuesday's ride, Wednesday's long swim
  and Thursday's run before. When none does, the two take turns (1.2.0 owner
  decision, `MultiLayout.turn_order`): in a normal week a defaulted sport that had no hard quality session in the
  previous normal week steps down after the others, so the quality run and the quality swim alternate week by
  week, the first such week going to the one that had none the week before (else to the run, the ladder's
  order). Only the run and the swim take turns: the quality ride keeps its place, last (a turn it gave away
  cost a week on two ride days its only day for a second ride, and the ride chain then fell week after week). A
  deload, taper or race week keeps the ladder's order (its quality swim is a short or technique one), on the
  layout's grid or on the run's or the swim's own grid (a one-sport B race moves that sport's deload). A rebuild
  lays out the weeks over by today again, as the plan first built them, only to know whose turn it is (its
  current week after the last past week's Sunday, so a hard session there still keeps Monday free), so the
  weeks left keep their turns.
  A quality swim that is no hard session (a base week's technique swim, or one whose smallest set is over its
  dose cap even at the swim's peak week: threshold 6 x 100 m at 18% needs about 3400 m a week) never takes a
  turn from a hard run. Until the 1.2.0 live test the smallest threshold set was 8 x 100 m (about 4450 m a
  week at its 18% dose cap): a triathlete swimming under that, whose swim targets hold the start in whole
  100 m, had no threshold or interval swim in any sprint, olympic, 70.3 or custom plan, and the run never
  gave the swim a turn; the set now takes the reps the dose cap holds, down to 6. Nor does one the swim planner would make a technique swim (or drop) in that week: the
  swims are placed first, on the week layouts, and a normal week whose swim slot holds no threshold or interval
  set is then soft too and the weeks are laid out again (`_flat_swim_weeks`; a few swim days can hold far less
  than the swim's peak: an olympic on the default days swimming 3300 m a week places 3200 m though its targets
  reach 3600 m, and before this its build weeks gave the run's threshold session to a technique swim). A
  quality ride the bike planner finds too small for its slot is treated the same way: once the swims hold, the
  rides are placed on the week layouts, and a normal week whose rides placed fewer quality rides than its slots
  (`quality_too_small`: the long ride and that quality ride past the week's ride time) keeps only the slots
  they filled, so the day goes back to the run's or the swim's quality session and the long ride keeps the
  time the quality ride would have taken; a week where no other sport's quality session takes that day keeps
  its slot (and the easy ride on it). So does a week whose cap leaves its rides more than half a 45-minute easy
  ride further short of their target than with the slot (the freed day was the rides' only room for their easy
  ride), and the caps stay only when, against the same plan without them, no sport plans more than 10% less
  in all, nor more than 1% less while the sports' changes (each relative to its own total) add up to a loss
  (`_caps_cost_volume`; a cap that gives the swim a quality day can add a fifth to its metres for a few per
  cent of the runs, and stays): each week grows from what was planned, so a lost easy ride, or a run or swim
  the new layout leaves short, shrinks every week after it (before this, a 70.3 riding Wednesday and Sunday lost its Sunday easy ride and
  its bike build stalled at the long ride; a bike race with runs lost most of its run km). A cap or a slot
  given back moves the week's hard days, and so the
  hard-day spacing the next week starts from: where that leaves a later week no layout, the caps go back to
  those of the last layout that held and stay so, so a plan the first layout fit never fails for them. Those
  weeks are said once (`quality_too_small` "N week(s) plan fewer
  quality rides than their week layout first gave them: ...") and a given `bike_quality` counts them in
  `quality_not_kept`. Before the owner's second live test a 70.3 with `bike_quality` 2 kept a Thursday hard
  slot the rides made a 45-minute easy ride, and the run lost its threshold session in those base weeks
  ("no week layout fit") while the long ride was cut for a quality ride that was not there. A
  rebuild's stored weeks up to today with no threshold or interval swim count as soft in its replay; a rebuild
  plans its swims again from today's numbers, so a week the rebuilt swims are too small for the set gives the
  run its turn, and the turns go on from there. `quality_reduced` does not count a week whose quality swim is a
  technique swim only (a base week's): the swim planner places it on a free swim day with or without the
  layout's slot, so a slot stepped down there takes nothing away; it says in how many of its weeks the swims
  are too small for a threshold or interval set. No sport gets more quality slots than its own planner's kinds
  for the week hold (`MultiLayout.hard_counts`): the run's hard quality kinds (a
  base week of strides and one threshold run holds one), every quality ride, and the threshold and interval
  swims (a technique swim takes no slot: the swim planner places it on a free swim day). Before this a half with
  rides kept two hard run days in its base weeks of one threshold run, so its long ride had no day ("a
  supporting sport's long session yields first") and the second hard day held an easy run; every check passed,
  as nothing placed broke a rule. `slot_unused` now fails such a week (below), and a test re-runs each week's
  search with what the planners actually placed (`test_plan_shape.counterfactual_slots`): no slot the layout
  dropped may fit there. The warnings name the weeks (their `dates` hold every week or day they count, as does every warning of the plans; before the 1.2.0 live test a warning listed only the first 5): `quality_reduced` for the swim, `brick_run_quality` for a
  brick week's run, each saying in how many of them the other sport took its turn and, when a `bike_quality` of
  2 was given, in how many the week holds both quality rides, each on a hard day of its own, naming the what-if
  variant with one ("; 11 of them hold the 2 quality rides bike_quality gives, each on a hard day of its own (the
  what_if variant bike_quality_1 plans one)"). Before the re-review of the owner's second live test a 70.3 with
  `bike_quality` 2 and a Wednesday brick had no run quality and no quality swim in its build and peak weeks (its
  deloads, with one quality ride, kept a run quality session), and nothing tied that to the count given. Before the owner decision a
  brick week kept its quality run in every week and the quality swim stepped down in all of them (a real 70.3
  and sprint had no threshold or interval swim in the whole plan); before the 1.2.0 app test it was the other way
  round (no quality run in a brick week). The rest days stay the plans' usual Monday and Friday: it was the spacing,
  not the rest days, that pushed the long run off Sunday (with Monday alone as a rest day it still landed on
  Tuesday). Before this exception the long run usually went to Tuesday, and one land quality session a week did
  not fit. A plan of several sports that is not a triathlon (a run race with rides, `plan_sports`) keeps D5 with
  no exception, and its race's own sport comes first (`plan_tri.WeekSpec.first`): its long session on its own
  day (the long run on Sunday or `long_run_day`, the long ride on Saturday or `long_ride_day`, the long swim on
  Sunday or `long_swim_day`) and its quality sessions are placed before the supporting sports' sessions, which
  yield first: their defaulted quality sessions step down, then their long sessions drop for the week (warning
  `long_dropped`). Only then do the race's own defaulted quality sessions step down, and only after that does
  its long session take another day (warning `long_day_moved`). When the race's own long session is on Monday,
  every attempt first keeps the week's Sunday free of hard sessions for next Monday's long session (a calendar
  session on day 7), else a supporting long ride on Sunday left next week's long run no day (1.2.0 re-review
  RR-RUN-3 and MS-4: a run race with rides and `long_run_day` mon failed `no_week_layout` at week 2); the long
  ride then yields as above. So a marathon with `plan_sports` `run,bike` and the default days keeps the
  runs of the run plan alone (the long run Sunday, the quality runs Tuesday and Thursday) and rides easy; the
  long ride comes back in the weeks with room (a deload's one quality run leaves a day for it). In a week with calendar sessions where nothing fits, the layout drops one long session
  (swim, then run, then bike; then all of them; warning `long_dropped`); a triathlon week does the same when no
  layout fits on its days at all (three days a week with a brick), unless the athlete gave a quality count. A
  week with calendar sessions drops two of three long sessions before all of them (D-hard: hard calendar days
  Monday, Wednesday and Friday leave a 70.3's week one day for a long session, Sunday's long ride).
  Otherwise the plan fails plainly with
  `no_week_layout` and the session that could not be placed. The search stops after 20,000 placements; for 7
  days, 3 sports and up to 2 quality sessions each the worst case tries 499 placements (about 8 ms on a laptop;
  a test fails it above 50 ms).
- **Placement.** Swims first (the fewest days), then rides, then runs, each sport's own planner on the layout's
  days; a placed sport counts as a fixed session for the next. Each week keeps as many run days free for an easy
  run as the run's target needs beside its long run and quality sessions (each easy run at most the run
  planner's easy cap), on the days the other sports want least.
- **Bricks.** In build and peak normal weeks: the week's long ride, then a run straight after it (session key
  slot `-brick`, `brick: true`, role easy, timed): build weeks 15 minutes, then 5 more a week, up to 30; for a
  70.3 and a full then 5 more every other build week (`build_long_every`), up to 45, and each peak week 5 more
  than the build's last brick (15 without one; a short plan whose build ended at 20 minutes peaks at 25, 30,
  35, no longer jumping to 35), up to 45; sprint and olympic 30. Before the owner's Claude-app
  test (2d) a 70.3's build held its brick run at 30 minutes for every build week after the third and its peak
  reached 40 (G16; G14 and G15 grew no further than 35 and 40 either); now G14 and G15 reach 45 in their build
  and G16 in its peak. A triathlon whose brick run never reaches its peak (45 or 30) says so: `brick_held`, with
  its brick weeks and how the brick run grows ("the brick run reaches 40 min, not the 45 min of a 70.3's peak:
  the plan has 6 build and 1 peak week(s) with a brick ..."), and "the plan has no brick" when none fits. Its km
  come from the easy pace, and its structure reads in minutes ("45 min easy at ..."; before, "2700 s easy").
  A brick run counts toward the load, but not toward the run's weekly km (its target and the growth chain
  stay the run's own). A week whose long ride is not a long ride after all (rule 7 made it an easy ride after a
  B race, warning `b_race_capped`) has no brick.
- **The race** is one session (`sport` `tri`, role race) on the race date, its structure the legs (`triathlon:
  swim 750 m, bike 20.0 km, run 5.0 km`). The answer's `race` (in `plan_assess` too) gives `preset`, `legs`
  (`swim_m` in whole metres, `bike_km`, `run_km`), `event_minutes` and `plan_sports`. Before the 1.2.0 app test
  it gave `legs_km`, every leg in km to one decimal, so a sprint's 750 m swim read 0.8 km.
- **Combined load cap (rule 12).** One load model for all sports: each session's minutes x its sport's load per
  minute from the activity list, else the all-sport rate (warning `load_rate_fallback`). Over the cap a day's
  week is cut: an easy session shorter (a strides run's easy body too), the largest load first (ties: run, bike, swim; steps of 1 km, 5 minutes,
  200 m), then a quality session one rep shorter (runs and rides), then a reduced week's long session 5% of its
  week's target shorter. Each cut keeps its sport's floors (a long run: the distance's smallest long run, as in a
  plan of runs only), its week at least 0.6 x its target and its easy share; the cuts are in `acwr.cuts`, each
  in its sport's unit: a run's km ("run easy 2027-12-01 5.0 -> 4.0 km"; before, metres), a ride's minutes, a
  swim's metres. The
  days of week 0 (the rest of this week, before week 1) are capped too, before week 1: their sessions are cut the
  same way, and a day nothing can cut there (a long session of the calendar) is held (`acwr_floor`). The
  combined cap never cuts a quality swim or a normal week's long session, and `acwr_floor` says so. The cap shortens a strides run to the easy minimum, as it shortens an easy run (as a
  plan of runs does). A day over 1.3 with no planned session of any sport in the 7 days ending on it is not held: it is
  `acwr_unplanned`, as in a plan of one sport, and the `acwr_cap` invariant does not count it (before the
  owner's second live test such a day, four days before a 5K-with-swims plan's first session, was held as
  `acwr_floor`, "nothing left to cut").
- **Feasibility.** A triathlon: the weeks to the race against the preset's minimum (fail), then each leg as its
  sport's planner checks a race of that length, at warn level (the three sports share each week): the swim's
  start, peak week and longest swim (`base_m`, `peak_m`, `long_swim_m`: the leg, 2.5 x and 0.8 x it), the
  ride's start, longest ride and peak week (`base_min`, `long_ride_min`, `peak_min`: 2 h, 0.6 x and 1.5 x the
  leg's duration at the recorded ride speed, at most the long-ride cap and the ceiling; a peak held at the
  ceiling counts each ride's 5-minute rounding as reached; the longest ride at least 0.8 x what
  `long_short_of_race` says the leg needs, the leg's estimated duration at most the preset's longest ride, when
  that is the higher, with a `detail` naming it: before the owner's second live test a fictional full's
  275-min long ride passed a 240-min check while `long_short_of_race` said in the same answer that it was under
  0.8 x the 360 min the leg needs) and the run's start,
  peak week and longest long run (`base_km`, `peak_km`, `long_run_km`: the leg's distance's minimums; the
  longest run at least 0.8 x the leg, at most the run planner's longest run, when that is the higher: a 70.3's
  16.9 km), each
  check with `sport`; a leg with no long session by design (a sprint's swim) has no long check. A swim or run
  peak check whose limit is above the ceiling the preset's own share of its peak week holds the sport at (the
  same ceiling `peak_capped` names) is held to that ceiling, each session's 100 m rounding counting as reached,
  and its `detail` says so ("the planned peak is held at 4000 m by the 70.3 preset's swim share of its peak
  week (...), under the leg's 4750 m"); a ceiling the sport's history holds (1.3 x its biggest week) keeps the
  leg's limit. Before the verifiers' review of 1.2.0 a 70.3 whose swim the preset held at the start was
  `ambitious` for a 2.5 x leg check its own cap never let a week reach. Before the
  owner's live test of 1.2.0 the weeks were all a triathlon checked: a full on a few hours of riding a week and a
  longest swim about half the leg was `feasible`. `plan_assess` answers `per_sport` for every planned sport: the plan's
  sessions and peaks, and the sport's recorded weeks (`history`), its 4-week average and longest session as its
  own assess gives them, plus the run's lactate threshold pace (and Garmin's prediction for a run race), the ride
  speed, FTP and event minutes (a bike race's or the triathlon's bike leg's; a supporting ride has none), and
  the swim threshold. A race of one sport
  with other sports planned (`plan_sports`): that sport's own planner feasibility, as in a plan of that sport
  alone: a run race's weeks, start, peak week, longest long run and goal against the threshold and Garmin's
  prediction (`goal_vs_threshold`, `goal_vs_prediction`, `goal_unrealistic`), with its verdict and corrected goal
  (a ride's or a swim's checks for a bike or swim race), each check with `sport`; the what-if variants' verdicts
  follow it. Before the owner's live test of 1.2.0 such a plan checked nothing (`checks` `[]`): a 10K with swims
  and a goal far faster than Garmin's prediction was `feasible`, and its `goal_minus_5pct` variant said
  `feasible` while it added `goal_beyond_feasible`. A new sport is a warning (`base_min`).
- **Invariants.** Plan-wide: `one_session_per_sport_per_day`, `max_sessions_per_day` (2, calendar sessions
  included), `one_hard_per_day` (a brick is one; a long swim with one bike or run quality session is the
  `swim_share` day), `brick_shape` (a brick run on a day with a ride, the day's only
  run), `one_run_per_day` (a brick run counts), `slot_matches_sport` (each key's slot is its sport's),
  `no_adjacent_hard` (D5 across the sports, and nothing hard next to a brick, but a triathlon's long ride and
  long run as above), `hard_days_in_a_row` (D-hard: no more than 2 days in a row with a hard or long session of
  any sport, the calendar's, the race and the B races counted, unless the layout relaxed it there and
  `hard_days_relaxed` says so; a run of calendar days alone is not the plan's; an override that makes such a
  run is refused with it), `acwr_cap`, `calendar_counted` (run rule 6, each sport: the week layout gives no long
  slot to a sport whose calendar holds a long session that week, and one quality slot fewer per hard calendar
  session of the sport) and `quality_said` (a normal build or peak week without a quality session of a
  sport the plan gives quality sessions to has a warning that says why: that sport's `quality_too_small`,
  `quality_dropped`, `quality_reduced`, `q1_dropped`, `brick_run_quality`, a week without swims, the load
  cap; or a hard calendar session of the sport, a B race in the week, an applied `rest` or `easy` override
  that took a session of the sport that week, or an applied `cap_week_km` of the sport on that week: before the
  1.2.0 release review a run week capped at 3 km failed the plan), `long_said` (every normal or deload week, on
  the sport's own grid, of a sport with long sessions holds one, or a warning dated in the week says why: the
  layout's `long_dropped` naming the sport, `long_run_dropped`, `long_ride_dropped`, `long_swim_dropped`, the
  load cap's `acwr_cut` when it names the sport's long session (a ride's cut says nothing of a missing long
  run), a B race's `b_race_capped`, a `calendar_long` of the sport (a calendar session of at
  least 0.8 x the week's long target that `get_daily_status` does not call long, or the week's days for one
  within 2 days of another week's long calendar session); or the week is too small for one by the sport's rule 3, or
  holds a B race, a blocked date, a long or hard calendar session of the sport or the athlete's own edit), `deload_lower` (L1, each sport: a deload week places less than the normal week right before it as placed, with
  what that week counts besides: its calendar's share, rule 7's cut and a load-cap cut made after the deload was
  placed; not where a blocked date, a B race or the athlete's edit touches the pair. The chain holds every
  sport's deload target one rounding step under the week before as placed, so a swim deload with more free swim
  days than its capped week no longer swims more), `slot_unused` (every long or quality slot the week layout gives a sport in a normal or deload week holds
  that sport's long or quality session, or a warning dated in the week says why, as for `long_said` and
  `quality_said`; a week too small for the long session, a technique or soft quality swim and the facts
  `long_said` names need none); then each sport's
  own set, prefixed (`run.growth_cap`, `bike.long_cap`, `swim.easy_share`, ...).

**Answer shapes.** A plan of several sports keeps the run plan's week keys (`target_km`, `planned_km`, `long_km`
are the runs'; a week with a brick adds `brick_km`, its brick runs' km as shown, which `planned_km` leaves out:
until the app test only the sessions gave them) and adds `sports` with one block per other planned sport in the same shape:
`{"unit", "target", "planned", "long"}`, `unit` `min` for rides and `m` for swims. The summary adds `by_sport`:
per sport `unit`, `sessions`, `hard_or_long`, `peak` and `peak_long`, and `brick.sessions`. The plans of one
sport keep their shapes: a bike plan's week has `sports.bike` with `target_min`, `planned_min` and `long_min` and
its summary `peak_min` and `peak_long_min` (G9, G10); a swim plan's week has `sports.swim` with `unit`, `target`,
`planned` and `long` and its summary `peak_m`, `peak_long_m` and `sport` (G11, G12).

**B races in a plan of several sports** (1.2). Every B race kind, as in a plan of one sport. Each sport's planner
gets only the B races that shape it (D5: a `run` or `bike` B race the runs and rides, a `swim` B race the swims, a
triathlon all three; `plan_multi.sport_b_races`, `plan_engine.windows_for`), and keeps its own race-day and
recovery rules: no session of that sport on the race day, only easy sessions in its window (strides on the
mini-taper days for the runs), its B weeks' volume from the window factors and its long session 5-13 days
before and first after the race limited (rule 7; the long run before it only when the race has a run: a bike B
race holds no long run before it). A B race no planned sport shares a group with is not planned
around (`b_race_other_sport`).
- **One week grid, per-sport kinds.** The weeks are the same for every sport; a week's kind and phase are the
  runs' (else the rides', else the swims'). When a B race shapes only some sports (a run B race in a triathlon),
  the other sports keep their own grid (no B week, their own deload) and their `sports` block says so with
  `kind` (only then, so a plan without B races keeps its bytes).
- **Week layout.** A sport's long and quality sessions never go on its window days, its B weeks plan no quality
  session, and the B race counts as a hard calendar session of its day (a triathlon B race as a brick: no hard
  session of any sport the day before or after; a run B race still leaves room for an easy swim that day, D5).
  In a B week where nothing fits, the layout drops the long session of a sport the race shapes first (then any,
  two, all; warning `long_dropped`, "B race week"). A triathlon's long ride and long run may still be on
  adjacent days outside the window (`long_pair`, never next to the B race itself: it is a calendar session), the
  ride first as in every week (G16's week after the race: the window keeps Monday to Thursday easy, so the long
  run goes Friday and the long ride Sunday, not Saturday).
- **One B race session.** The answer has one session per B race (key slot `-b`, role `b_race`, its kind as the
  structure), `b_races` with each window, and `acwr.b_races` with its minutes and load.
- **Race sessions carry their numbers** (every plan type). A B race session has its `sport` when it is not a run
  (its kind's: `bike`, `swim`, or `tri` for a triathlon kind; a run B race has none, as every run session), `minutes` as the load model counts them (`acwr.b_races`, or
  the kind's default without a load model) and `km` null (no distance is planned). A triathlon's race session
  has the event's `minutes` (`race.event_minutes`) and `km` null (its legs are in its `structure`); a run race
  whose race step has no pace gets the goal's minutes, else those of the time a plan without a goal paces from.
  Until the app test a B race had `km` 0.0, `minutes` null and, in a run plan, no `sport` (a bike B race read as
  a 0 km run), and a triathlon's race `minutes` null and `km` the sum of its legs. The days a rebuilt plan
  keeps as stored are left as they are.
- **Load.** The combined cap counts each B race at its estimated minutes x the all-sport load per minute, as a
  run plan does.
- **Invariants.** With a B race to plan around: each shaped sport's `b_windows` (`run.b_windows`, ...) and
  `b_race_day` (no session of a sport the race shapes on its day); `no_adjacent_hard` and `one_hard_per_day`
  count the B race as a hard session (a triathlon one as a brick).

**Overrides in a plan of several sports** (1.2). The eight kinds of a plan of one sport, each routed to the
planner of its sport (its own checks and unit: `km` for runs, `minutes` for rides, `m` for swims). Which sport:
- the override's `sport`; else the session its `key` names (a brick run's key is refused, `brick_session`: rest
  its day instead); else its unit (`km` a run, `minutes` a ride, `m` a swim);
- else the day: `easy {date}` takes the day's hard or long session and `cap_long {date}` its long session (one
  hard session a day, so there is one); `cap_km {date}` the day's only session;
- `rest {date}` without a sport rests **every** sport that day, the brick's run with its ride (`rest` with
  `sport` run on a brick day drops the brick run only; `sport` bike drops the ride and its brick run);
  `swap {date, date_b}` without a sport swaps every sport's sessions of the two days (the plan-wide
  `no_adjacent_hard` judges it, with D5's groups and the long pair, as it judges a swap of one sport); `long_run_day` without a sport moves the long run;
- anything else on a day with several sports (`cap_km {date}` on a day with a run and a ride, `cap_week_km` with
  neither a sport nor a unit) is refused: `sport_required`. A sport the plan does not schedule: `not_for_sport`.

After the sport's own checks, the edit must keep every plan-wide rule (two sessions and one hard session a day,
D5, the bricks, the B races, the combined load cap) and never raise any sport's weekly volume or long session:
otherwise it is undone and refused with the rule (`raises_load` for a volume). Reduce-only edits count as built
for the load cap (a dropped brick run too); after a move the combined cap cuts again (only cuts). Only the
applied edits are stored.

**What-if in a plan of several sports** (1.2). The goal +-5% (+-5 minutes for a half or marathon run race) when
the race has a goal and its sport's planner reads it: a triathlon's `goal_time` shapes no session yet, so a
triathlon has no goal variants. Per scheduled sport one quality session a week fewer and one more
(`quality_per_week_<n>`, `bike_quality_<n>`, `swim_quality_<n>`, 0 to 2), each a count given (`quality_given`,
so `quality_per_week_2` and `swim_quality_2` plan two sessions, not the default), left out when the quality the
plan resolves does not change, when no week layout fits it, or when its plan is the base plan again (the same
weeks session for session, the same verdict and warnings; 1.2). Each variant: `variant`, `goal_time`, `quality` (per sport), `by_sport` (per sport `unit`, `peak`,
`peak_long`, `delta_peak`, `delta_peak_long`), `verdict`, `checks_failed` and `checks_passed` (the feasibility
checks it fails that the base plan passes, and the other way round, each as `<sport>.<id>` when the check has a
sport: `swim.peak_m`), `warnings_added`, `warnings_removed`, `invariants_ok`. The plan's own answer gives
`quality_resolved`, the quality sessions a week each sport plans from (the layout's counts): the inputs echo
keeps what was given or its default, so a 70.3 echoes `quality_per_week` 2 and plans from 1 (its preset), which
until the app test only the what-if variants' `quality` showed. At most 2 + 3 x 2 rebuilds; a triathlon builds in well under a second (G16 with its variants: about 0.4 s on a
laptop). `what_if` is not part of `content_hash`.

Not yet for plans of several sports: a course. Tracking, the daily `plans`, the weekly `by_sport`, the weekly
review and the Garmin writes handle each sport's sessions as in a plan of one sport (a brick run is a run; the
weekly review counts its km in the run's week). A rebuild keeps the week grid of the first build (`born`), not
the stored history and basis: an accepted review cut and a B race that has passed (its recovery days and the
limit on the first long session after it) are not carried into a rebuild yet, as they are in a plan of one
sport. In a rebuild's current week the layout has only the days after today: it holds what still fits there,
every quality count may step down and any long session drop (in the ladder's order, then two, then all;
warnings `quality_reduced` and `long_dropped`, "this week ..."), so a rebuild on a Thursday to Saturday never
fails for want of days. A sport with no day of its own left after today has no long session that week either,
and `long_dropped` says "no swim day of the week is left after today" (unless its long session is already
behind, kept from the stored plan); the swims' `volume_capped` then says "no swim this week after today". Its easy sessions still follow each sport's planner (the runs and rides plan the whole
current week, the swims the days after today), as before.

### Fitness plan

Release 1.2.2, built by the rules v5 engine. It adds no rule to a race plan and does not change `RULES_VERSION`;
its own version is `FITNESS_RULES_VERSION = 1` in `ext/plan_fitness.py`. Of the v5 items above, these reach a
fitness plan:

- *C6.* A sport's deload after normal weeks that had room for none of its quality sessions plans none either,
  and `quality_reduced` says so in the deloads' own text (G18: the swims' deloads of weeks 8 and 12, whose
  build weeks have no day for a quality swim).
- *V2-F4.* A fitness plan never refuses a runner for a low volume, of runs alone too, and never starts one at
  the 15 km a new runner starts at beside a race: a runner under 8 km a week (`run_start_km`), under the 4 km
  easy minimum too, starts at 8 km (below, "The start"), before the coordinator's own check reads the weeks.
- *C7.* `support_ramp` is not said: a fitness plan has no race and no supporting sport, and each sport grows to
  the hours asked for (`fitness_split`, `peak_capped`, `target_beyond_block` say how far).
- *V2-F6.* `calendar_in_taper` and `calendar_in_b_window` are never said: there is no taper, race week or B race.
- *Decision 3.* `calendar_on_rest_day` is said as in a race plan, in the same words (its text has no race term).

A fitness plan is a training plan with no race, for someone who wants to get fitter or train more. You pick the
sports (any of run, bike, swim) and the hours a week you want to reach. The plan is a block of weeks that grows
each sport from your recent weeks toward its share of those hours under the race plans' safety rules, then holds
there, with deloads; it has no taper, no peak, no race week and no race session. It is training only: it reads
and plans hours, km, minutes and metres, and nothing about the body or food. The engine computes every number;
the chat model only explains.

**Inputs** (`plan_assess` and `plan_preview`; `goal` `fitness` turns them on, the default `race` is every plan
before 1.2.2):

| Argument | Value | Default |
|---|---|---|
| `goal` | `fitness` | `race` |
| `plan_sports` | any of `run`, `bike`, `swim`, each once; required | none |
| `target_hours` | 1 to 14: hours a week over the planned sports, at least 1 for each | required unless `sport_hours` |
| `sport_hours` | your own split, `run:2,bike:3`: every planned sport, each from 1 hour (run at most 8, bike 12, swim 6); it must add up to `target_hours` when both are given | shared by your recent weeks |
| `weeks` | 4 to 24, the block's length in whole weeks | 12 |
| `run_days`, `rest_days`, `bike_days`, `swim_days`, `long_run_day`, `long_ride_day`, `long_swim_day`, `max_long_km`, `max_long_ride_min`, `max_long_swim_m`, `swim_threshold`, `pool_length`, `blocked_dates`, `overrides` | as in a plan of several sports | the same defaults |
| `quality_per_week`, `bike_quality`, `swim_quality` | 0 or 1 | 1 for each sport |

Refused with a fixed text: `race_date`, `race_distance`, `distance_km`, `goal_time`, `b_races`, `course_id`,
`sport`, `tri_preset`, `legs` and `brick_day` ("a fitness plan has no race: leave out ..."), a quality count of
2, a sport with under 1 hour, and `target_hours`, `sport_hours` or `weeks` without `goal` `fitness`. A stored
plan keeps its goal: `plan_preview` with the `plan_id` of a race plan and `goal` `fitness` (or the reverse) is
refused.

**The rules table** (`FITNESS_RULES`, `ext/plan_fitness.py`; every other number is a race plan's):

| Rule | Value |
|---|---|
| `block_weeks`, `block_weeks_range` | 12 weeks; 4 to 24 |
| `base_weeks` | the first 4 weeks of the plan's grid are base weeks, the rest build weeks |
| `target_hours` | 1 to 14 hours a week |
| `sport_hours_min`, `sport_hours_max` | each planned sport at least 1 hour; run at most 8, bike 12, swim 6 |
| `split_min_share` | 0.15: in the default split no planned sport gets under 15% of the hours (or under its 1 hour, or over its limit) |
| `run_start_km` | 8 km: a runner under 8 km a week starts there |
| `swim_week_max_m` | 12,000 m: the most swimming a week, whatever the history and the hours asked for |
| `quality_max` | 1 quality session a week per sport |
| `lead_order` | run, bike, swim: the first planned one leads the week layout |
| `what_if_hours` | 1 hour: the what-if variants |
| `horizon_days` | 14 (internal, see "How it is built") |

**How the hours become volume.**

- *The split.* With `sport_hours` the hours are yours (`fitness.split` `given`). Otherwise the target is shared
  by each planned sport's recent hours (the mean of its last 4 weeks; `history`), no sport under 15% of the
  hours or under 1 hour, so a sport you have not done lately still gets a share, and none over its own limit
  (run 8, bike 12, swim 6 hours); with no recent activity of any planned sport, equally (`even`); one sport
  takes all (`single`).
- *The unit.* Rides are planned in minutes. Run hours become km at the middle of the easy pace band the plan
  shows (most of the plan's running is easy, so a week at the target takes about the target's time); without a
  lactate threshold, at your recorded mean run speed, else 5:45/km. Swim hours become metres at your recorded
  mean swim speed, else 2:10 per 100 m. The result is whole 100 m of running and swimming and whole minutes of
  riding. The assumption `fitness_split` says the split and each speed: "8 h a week shared by your recent weeks'
  hours per sport, no sport under 15% or 1 h: run 2.9 h = 26.0 km at 6:40/km (the middle of your easy pace
  band); bike 3.9 h = 234 min; swim 1.2 h = 3600 m at 2:00/100 m (your recent mean)".
- *The ceiling.* Each sport's weekly target never passes the larger of its start and its share, and never its
  own planner's ceiling from your history either (runs: the larger of 1.2 x the biggest week of the last 8 and
  the start + 15 km; rides: 1.3 x and + 3 h; swims: 1.3 x and + 6 km). A swim week is at most 12,000 m whatever
  the history (`swim_week_max_m`, owner's decision 5; `plan_swim.ceiling_cap_m`): a swim target over that warns
  `target_capped` ("the swims' target of 18000 m a week (5 h) is over the most a fitness plan plans of them in
  a week, 12000 m: ..."). Before that decision a fitness plan's swims had a supporting swim's limit, 6000 m (4 x
  the 1500 m it is sized for), so 3 hours of swimming were held at 6000 m; a race plan's supporting swim keeps
  that 6000 m. The growth cap and the long swim's cap (below) are the same under the higher limit.
- *The start.* Each sport starts at the mean of its last 4 weeks. A rider under 1 h a week and a swimmer under
  2000 m start at their planner's start (1:30, 2000 m), and a runner under 8 km a week (none recorded too)
  starts at 8 km, two runs of the easy minimum (warning `sport_new`: "under 8 km of running a week recorded
  (3 km): the runs start at 8 km a week"). Under 4 km a week the run planner has no week to plan, and the 15 km
  a week a new runner starts at beside a race is more than a fitness plan asks of one.

**How it is built.** `plan_fitness` plans nothing itself. Every fitness plan, of one sport too, is built by the
coordinator of the plans of several sports (`plan_multi.build_combined`) with each sport's own planner, session
library and Garmin thresholds, the shared week layout and the combined load cap, exactly as a race plan of those
sports. It gives the coordinator:

- *The weeks* (`plan_fitness.skeleton`): from week 1 to the block's last week, the first 4 base weeks and the
  rest build weeks, a deload after every 3 normal weeks (a race plan's cadence); no peak, taper or race week.
  The grid depends only on its first week. Week 1 starts on the next Monday (today when today is a Monday); the
  days left of this week are week 0, easy sessions only, as in a race plan, and do not count in `weeks`.
- *The sizing.* With no race, every sport is sized as a supporting sport of a plan of several sports: the runs
  by the 10K's rules (long run at most 20 km and 1:45, threshold at most 12% and intervals 8% of the week), the
  rides as for a 60 km ride with long rides of at most 3 hours, the swims with a long swim of at most 1.1 x your
  longest recent swim (1500 to 4200 m), a plan of swims alone too.
- *Growth and hold.* Each sport grows by the growth cap (8% a normal week; a new rider 30 minutes, a new swimmer
  500 m) from the weeks as planned, and deloads to 0.78. When a week's target reaches the sport's share it holds
  there (warning `peak_capped`: "weekly km held at 26.0 km: your fitness target for the runs, 2.9 h of 8 h a
  week (at 6:40/km); deloads still apply"). A sport already at or over its share holds its start, never less
  (warning `target_at_start`).
- *Quality.* One quality session a week per sport by default, at most one. Base weeks plan nothing at or above
  threshold: strides for the runs (the run base phase is strides only), sweet spot for the rides, technique for
  the swims. Build weeks take the sports' own kinds in turn (threshold and intervals). A default steps down in
  a week that has no room for it (`quality_reduced`); a count you give is kept or the plan fails with
  `no_week_layout`, as in any plan of several sports.
- *The lead sport.* The week layout needs one sport to lay out first: the first planned of run, bike, swim. Its
  long session takes its day first and its quality session steps down last.
- *The long ride and the long run (owner's decision 6).* A fitness plan that schedules runs and rides may hold
  the triathlon's pair, the long ride the day before the long run (`plan_tri`'s `long_pair`, exactly as in a
  triathlon: each of the two days holds its long session as its only hard session, with no hard calendar
  session there; `plan_multi.long_pair_allowed`), so the default long ride is on Saturday before Sunday's long
  run. Every other hard-day rule stands: hard or long run and ride days are otherwise never adjacent, at most
  2 days in a row hold a hard or long session (the pair is those two, so Friday and Monday hold none), one hard
  session a day, and the pair is never the other way round (a long run the day before the long ride).
  At each step of the layout search Saturday is tried first, with the same quality counts and long sessions
  as any other day (`MultiLayout._pin_options`), so the weekend itself is never bought with a session; a
  `long_ride_day` you give is kept, and when your days do not allow Saturday (no ride that day, or the long
  run there) the long ride takes another day: the day before the long run where that pair fits, else a day
  apart from it, as before. A race plan with a supporting sport is unchanged: its long sessions stay a day
  apart. Before this decision the long rides of G18 and G19 were on Tuesday or Thursday; with the weekend
  holding both long sessions the midweek has a hard day for the quality ride, which no longer steps down in the
  build weeks (in G18 the swims' quality session does instead, first in the ladder). The pair lets more
  layouts fit, and which session steps down or which long session yields in a full week is still the ladder's
  order (swim, run, bike), so a plan can now keep its quality ride or long ride where it kept a quality swim or
  the long swim before. G18: every long ride on Saturday, a sweet spot or threshold ride on Thursday in the build weeks (week 5's long ride 120 min for 125
  beside it, and its rides reach their 224 min), easy swims for the technique swims there, and three easy runs
  of 4.1 and 4.3 km for two of 6.2 and 6.5 km in weeks 2 and 3 (Saturday's run moved midweek). G19: every long
  ride on Saturday; weeks 5 and 7 plan a quality ride again (55 min, the short set) where a 75-minute easy ride
  was, so they ride 165 of 186 min as its base weeks do (`volume_capped`).
- *The horizon.* Inside the engine a plan needs a race date. A fitness plan's is its last day + 14 days
  (`horizon_days`), past every rule that counts days to a race (the late long session's 14 days, the last
  quality session's 2 or 3), so none of them touches a week of the block; the load ratios are read to the
  block's last day. That date is never answered or stored as a race.

**The answer** is a plan answer with `fitness` in place of `race` and `b_races`:

- `fitness`: `rules` (1), `target_hours`, `split` (`given`, `history`, `even` or `single`), `end_date` (the
  block's last day, a Sunday), `weeks`, `planned_hours` (the hours each week's sessions take, week 1 first) and
  `by_sport`: per sport `target_hours`, `unit`, `target` (its share in km, min or m), `recent_hours`, `start`,
  `block_peak` (the biggest normal week's target), `reached_week` (the first week at the target; 0: at it or
  over it before the block; null: not in this block) and then `block_planned` (the most a week of the block
  plans, what its sessions add up to) and one of `weeks_more` (the fewest weeks more the growth cap and the
  deloads need), `held` (true: the sport's days hold no more, so its last normal week planned less than its
  target and more weeks alone do not reach it) or `capped_at` (the swims' weekly limit; with `weeks_more` or
  `held` beside it, counted against that limit, when the block ends under it too).
- `inputs` has `goal`, `end_date`, `target_hours` and `sport_hours` (when given) and no `race_date`,
  `race_distance`, `goal_time_s`, `b_races`, `sport` or `distance_m`. `acwr` has no `b_races`. With runs,
  `quality_per_week` and `max_long_km` are the numbers the plan uses: 1 quality run a week unless you gave a
  count, and `max_long_km` at most 20 (`plan_fitness.RUN_LONG_MAX_KM`, the cap of the 10K the runs are sized
  for; a larger one given is echoed as 20). A plan without runs echoes neither. Before the 1.2.2 review the
  echo showed a race plan's defaults (2 and 32.0) beside a plan of 1 quality run and 20 km long runs. Inside,
  the default count is still the default (`plan_fitness.run_quality_from_echo` reads the echoed 1 back as
  it), so the week layout may step it down in a week with no day for it, as before.
- No text names a race. `missing` never lists `marathon_pace`, `event_duration`, `goal_vs_threshold` or
  `goal_vs_prediction` (`plan_fitness.RACE_ONLY_MISSING`), and the coordinator's and the planners' warnings
  have a fitness plan's own words where a race plan's name the race (`plan_engine.has_race`): `long_dropped`
  "8 week(s) without a long bike session: the runs are laid out first (the plan's order: run, bike, swim) and
  keep their long session and as many quality sessions as fit, so the long bike session yields (one hard
  session a day and the hard-day spacing)" (a race plan: "a supporting sport's long session yields first, so
  the race's own sport keeps its long session ..."); `swim_quality_dropped` "... (next to a hard swim or
  blocked)" and `long_swim_dropped` "... (next to another hard swim or blocked)", without "in a B window or
  too close to the race"; `long_held` "the longest long run a fitness plan and max_long_km allow (20.0 km)";
  `long_ride_dropped` "... at its own share of the week (86 min) it is under one easy ride"; `volume_capped`
  "... (the week's other sessions or a calendar swim take ...)"; `acwr_unplanned` "the recorded load or the
  Garmin calendar's sessions take it there". `test_plan_fitness.NoRaceWordInAnyFitnessAnswer` builds 90 fuzzed
  plans (every sport set, day sets, block lengths, blocked dates, calendar sessions) and fails on a race term
  in any key or string of the answer, the assessment or a refusal. Before, about 4 in 10 fitness plans of
  several sports said one.
- `feasibility`: `feasible` when every sport reaches its target in the block or is at it, `ambitious` when one
  does not (check `target_reached`, with the block's peak and the target) or a sport is new (`base_min`); never
  `unrealistic`, since the plan only plans what the rules allow.
- `what_if`: the target 1 hour lower and 1 hour higher (`hours_minus_1`, `hours_plus_1`; your own split scaled
  with it), each with `target_hours`, `verdict`, per sport `target`, `block_peak` and `reached_week`, and
  `invariants_ok`; a variant outside the inputs' limits is left out.
- Warnings of its own: `target_beyond_block` (a sport ends the block short of its target: what the biggest week
  plans, at least how many weeks more, and "preview the plan again when the block ends"; for a `held` sport
  instead "the swim days of the last weeks hold no more than they plan (volume_capped names the weeks and what
  holds them), so more weeks alone do not reach the target: another swim day a week leaves room"), `target_capped`
  (beside `target_beyond_block` against the 12,000 m limit when the block ends under that too: "the swims do not
  reach 12000 m a week, the most a fitness plan plans of them, in this block: its biggest week plans 7300 m;
  ...; at least 9 more week(s) after it. ..."; `feasibility`'s `limit` is then the limit, not the target),
  `target_at_start` and the run's `sport_new`. Every other warning is the coordinator's.
- `plan_assess` answers `fitness`, `weeks`, `per_sport` (the recorded weeks beside the plan's peaks),
  `assumptions`, `acwr` and `feasibility`, and no `race` or `weeks_to_race`.

**Rolling blocks.** A block is not the end of the plan. `plan_preview` with the plan's `plan_id` and the same
arguments, on any later day, builds the next block: the week grid of the first preview stays (week numbers go
on, the deload falls in every 4th week of that grid, weeks 5 and later are build weeks), each sport starts from
the Garmin weeks of that day, so from what you really did, and the block runs `weeks` weeks from then. The
store keeps the plan to its new last day. An active plan is finished the day after its last day, as a race plan
after its race; a block that is over cannot be started (`plan_activate`). A finished fitness plan still goes
on: for 28 days after its last day (`plan_fitness.CONTINUE_DAYS`), `plan_preview` with its `plan_id` builds the
next block on the same week grid and stores it as the plan's next version, and the plan is a draft again
(`stored.continued` true; the note says so), which `plan_activate(plan_id, version, action "start")` starts
after the user agrees, as any draft; tracking, feedback and the earlier versions stay with the plan. Like any
draft it is removed when it is not used for 30 days. After the 28 days the preview is a new plan's and is not
stored: "The preview was not stored: this fitness plan ended more than 28 days ago (on 2028-02-20): leave
plan_id out to start a new plan." A race plan that is finished stays so. Before the 1.2.2 review the plan's own
warning said "preview the plan again when the block ends", and from the day after it the answer was "there is
no open plan with this plan_id".

**Invariants.** A fitness plan is checked by the coordinator's invariants, each sport's own included, unchanged:
`<sport>.growth_cap`, `deload_depth`, `deload_lower`, `long_cap`, `long_step`, `easy_share`, `peak_ceiling` and
`bands_match_roles`, then `one_session_per_sport_per_day`, `max_sessions_per_day`, `one_hard_per_day`,
`brick_shape` (no brick is planned), `one_run_per_day`, `slot_matches_sport`, `no_adjacent_hard` (with the
triathlon's exemption for the long ride the day before the long run, in a plan of runs and rides),
`hard_days_in_a_row`, `rest_days`, `acwr_cap`, `calendar_counted`, `quality_said`, `long_said` and `slot_unused`.
The race-only ones are not listed: `a_taper`,
`peak_long_timing`, `last_quality` and `b_windows` (`plan_fitness.RACE_ONLY_INVARIANTS`). Three are its own:

| Invariant | Fails when |
|---|---|
| `fitness.no_race` | a session is a race or B race, a week is a taper, race or B week, a phase is not base or build, a session is after `end_date`, or the answer has `race`, `b_races` or `race_pacing` |
| `fitness.block` | more than 3 normal weeks in a row |
| `fitness.target` | a week of a sport targets or plans more than the larger of its start and its share of the target (within the sessions' rounding) |

A sport that falls short of its week (a full calendar, a blocked date) grows again from the week as planned, as
in a race plan, so a held sport's target can dip under its share for a week; no invariant holds it up.

**The block's end in the status reports.** With an active fitness plan whose block's last day is today or
within 7 days, `get_daily_status` (`plan.block_ends`) and `get_weekly_status` (`training_plan.block_ends`, for
a block that ends in the reported week or within 7 days after it) say so in one sentence: "The plan's block
ends on 2028-02-20: plan_preview with its plan_id and the same arguments plans the next block."
(`plan_tracking.block_ends`, `BLOCK_ENDS_DAYS`). It feeds no flag, level or recommendation.

**Everything else works as for a plan of several sports**: `plan_get`, the day keys, `overrides` (they still
only move or reduce), the calendar's own sessions, `plan_activate`, tracking and `log_feedback`,
`get_daily_status` and `get_weekly_status`, `plan_review_week` and `accept_changes`, and the Garmin writes
(`plan_commit` writes the sessions of every planned sport). The store's `race_date` column holds the block's
last day.

**An example.** A fictional athlete who runs about 21 km, rides 2:45 and swims 2.2 km a week asks for 8 hours
(golden G18: `plan_preview(goal="fitness", plan_sports="run,bike,swim", target_hours=8)`):

| Week | Phase | Kind | Run km | Long run | Ride min | Long ride | Swim m | Quality | Hours |
|---|---|---|---|---|---|---|---|---|---|
| 1 | base | normal | 22.9 | 10.8 | 178 | 105 | 2400 | strides, technique | 6.4 |
| 2 | base | normal | 24.8 | 12.3 | 192 | 90 | 2500 | strides, sweet spot, technique | 6.9 |
| 3 | base | normal | 26.0 | 13.0 | 208 | 105 | 2700 | strides, sweet spot, technique | 7.4 |
| 4 | base | deload | 20.3 | 10.1 | 162 | 80 | 2100 | strides, technique | 5.5 |
| 5 | build | normal | 26.0 | 13.0 | 224 | 120 | 2900 | threshold run, sweet spot | 7.6 |
| 6 | build | normal | 26.0 | 13.0 | 234 | 130 | 3100 | interval run, threshold ride | 7.8 |
| 7 | build | normal | 26.0 | 13.0 | 234 | 130 | 3300 | threshold run, sweet spot | 7.9 |
| 8 | build | deload | 20.3 | 10.1 | 183 | 100 | 2500 | threshold run | 5.7 |
| 9-11 | build | normal | 26.0 | 13.0 | 234 | 130 | 3500-3600 | interval or threshold run, sweet spot or threshold ride | 7.9-8.1 |
| 12 | build | deload | 20.3 | 10.1 | 183 | 100 | 2800 | threshold run | 5.9 |

The runs reach their 26.0 km in week 3, the rides their 234 minutes in week 6 and the swims their 3600 m in
week 9 (two swims of at most 1500 m until week 9, three of 1200 m in weeks 10 and 11), and all three hold, so
the verdict is `feasible`. Every week has its long ride on Saturday and its long run on
Sunday (the pair below, "The long ride and the long run"), which leaves Tuesday for the quality run and
Thursday for the quality ride. The build weeks have no day left for a quality swim (the swim days hold those
four sessions, one hard session a day), so the swims are easy swims there, and two quality rides are the short
set in weeks too small for the full one; all of it is said in warnings (`quality_reduced`,
`quality_shortened`, `quality_too_small`).

**Golden plans** (`ext/tests/test_plan_fitness.py`, fictional athletes; rewrite with
`cd ext && PLAN_FITNESS_GOLDEN_WRITE=1 python -m unittest discover -s tests -t tests -p test_plan_fitness.py`): G17 (runs alone, 4 hours from about 13 km a
week: 14.3 to 26.5 km in 12 weeks, 36.0 km not reached, at least 5 more weeks), G18 (the example) and G19 (runs
and rides already at their own split of 3.4 and 3.1 hours: an 8-week block that holds 30.6 km and 186 minutes,
with its deloads). The fitness plan changes nothing in G1-G16: a race plan never calls into `plan_fitness`
(`test_properties_plan_fitness.RacePlansUnchanged`).

### Warning texts and their numbers

The warning, assumption, structure and refusal texts are checked as text, in every sport:

- An article before a role, kind or sport is chosen for the word (`plan_engine.a_an`): "an intervals ride",
  "an easy swim", "an olympic triathlon B race", "an mp session", "a long run". Until the app test the texts
  hard-coded "a", so a sprint's small week said "the week is too small for a intervals ride" (G13, G14 and G16
  change only in that text). `test_plan_text_lint` fails on any "a {...}" written into the plan modules' source,
  and lints every text of the goldens and of fictional plans of every role and pool unit for "a" before a
  vowel, "an" before a consonant and yards paired with a per-100-m pace (or metres with a per-100-yd one).
- Every number a warning states about the plan matches the answer: `test_plan_warning_numbers.problems(plan)`
  reads the known texts and compares their metres, km, minutes and times with the final sessions, weeks and
  inputs (after the load cap's cuts, the edits, a yard pool's whole-yard sets and the display rounding). It runs
  on every golden plan (G1-G19) and on fictional plans in the unit tests. It
  reads the swims' `volume_capped` (longest swim, metres, swims, metres not placed), every `volume_capped`'s
  final numbers (below), `peak_capped` (the ceiling against its terms and every week's target), `b_race_capped`
  (the race-week runs at most its km, the long run or ride it holds that long), `long_ride_shortened` (the long
  rides under the longest recent ride and its share of the week as their minutes), "Garmin's prediction" in
  `mp_below_band`, `mp_clamped` and `goal_beyond_feasible` (a time off the whole minute never stands alone),
  `goal_beyond_feasible`'s corrected goal (feasibility's, its pace over the race distance, and the race block's
  race pace), the race sessions (a B race's sport, `km` null and the minutes `acwr.b_races` counts; a
  triathlon's event minutes), each week's totals (below) and `brick_km`.
- A week's `planned_km` is the sum of its runs' `km` as shown (one decimal each), and a swim week's
  `sports.swim.planned` (and `summary.peak_km`, `peak_m`) the sum of its swims' whole metres, so the week adds up
  to what its sessions say. Until the app test the metres were summed before rounding, so a week could say 0.1
  km more or less than its sessions add up to (G4, G8, G13, G14 and G15 change by 0.1 km in a few weeks, G5's
  `summary.peak_km` by 0.1 km, G12's swim weeks by 1 m; the what-if deltas follow).
- `b_race_capped` for the runs on a B race's mini-taper days says "held to at most 8.0 km" (since rules v5 it
  names the race and those days: "runs on the 3 mini-taper days of the bike B race on 2028-02-05 (2028-02-02
  to 2028-02-04) are held to at most 8.0 km; the km are not made up"): a strides run on such a
  day (its easy part on the 100 m step, the strides and their jogs on top) lands under the cap, where "held at
  8.0 km" read as the runs' own km.
- `volume_capped` describes a week as its planner built it. When the load cap later cuts a session of that sport
  in the week (`acwr_cut`; in a plan of several sports the combined cap) or the athlete's edits change its sessions
  (`overrides.applied`), the text goes on with what the week holds in the end, in every sport: "week 3: no swim is
  longer than 1600 m (...), so the week ends at 3200 of 3800 m (2 swims); ...; then the load cap's cut
  (acwr_cut) left the week at 3100 of 3800 m", "easy rides stop at 90 min, so the week ends below its target; then your edits
  (overrides.applied) left the week at 300 of 389 min" (`plan_engine.volume_after_passes`); a week the edits
  emptied keeps no reason of the week as built (rules v5): "week 1 was planned at 365 min; then your edits
  (overrides.applied) left the week at 0 of 389 min". Before the app test the
  text stayed as written: a 10K with swims said "the week ends at 3200 of 3800 m" beside 3100 m of swims the cap
  had cut, and a gran fondo week whose rides were all rested still said its easy rides stopped at 90 min. G5
  changes in that text (one week, after the load cap's cut). A run week's total there is its `planned_km`, the
  sum of its runs as shown (the fuzz found it 0.1 km off, the metres summed before rounding).
- `b_race_capped`'s held long run or ride ("the long run is held at 7.0 km, ...") goes on the same way when a
  later pass takes that long session further down or off its day: a small week's cut or a long ride that gives
  way so an easy ride fits ("; then fitting the week's target left it at 6.7 km"), the load cap's cut or the
  edits ("; then the load cap's cut (acwr_cut) left no long ride that day"; `plan_engine.held_after_passes`), and
  a held long run that is an easy run of its km ("the long run is an easy run of 4.2 km, ...; then the load cap's
  cut (acwr_cut) left it at 4.0 km", or "left no run that day"). A
  long ride rule 7 holds under one easy ride (45 min) is no long ride, and says so: "no long ride: 11 days
  before the run B race on ..., it would be under 45 min; the minutes it loses are not made up". Until the
  round-5 fuzz the text kept the number rule 7 gave ("held at 30 min" beside the day's 45-minute easy ride).

### Weekly review and what-if in every sport

Step E. `plan_review_week` reviews every sport the plan schedules, each in its own unit, by the same rules and
numbers as [Plan review rules v2](#plan-review-rules-v2) (step E kept `REVIEW_RULES_VERSION` at 1; 1.3.0 made it 2):

| Sport | Unit | Volume read from | Linked activity counted |
|---|---|---|---|
| run | km | the session's `km` | a run (as before) |
| bike | minutes | the session's `minutes` | a ride: road, gravel, indoor, virtual (`status_common.sport_group` bike), by its duration |
| swim | metres | the session's `m` | a swim: pool or open water, by its distance |

- **The answer.** A run-only plan answers exactly as before (no `sports`, run `metrics`). A plan with rides or
  swims answers `sports` (the sports it schedules, in the order run, bike, swim), `metrics.by_sport` (per sport:
  `unit`, `planned`, `due`, `done`, `completion_pct`, `sessions`, `long`, the easy RPE of both weeks, pain,
  HRV, nights, ACWR, flags, next week's `planned`; a run keeps its km metrics), and each change carries its
  `sport`. `from` and `to` name the unit (`minutes` for a ride, `m` for a swim). `run_only` is gone: no client
  of ours read it, and a plan with rides or swims now gets real changes; a client that still checks it reads
  it as missing (false).
- **Rules per sport.** A1-A3, A6-A8 as for runs, in the sport's unit. A2's ACWR is backed by the sport's own
  easy RPE. A3 is `long_ride_min` or `long_swim_m`. A4 only cuts next week by 10% (a ride's % FTP or
  heart-rate targets and a swim's easy sets have no pace band to slow). A5 compares a ride's average power
  with the planned time-weighted % FTP of its steps times the plan's FTP (power targets only), and a swim's
  moving speed with its planned metres over its planned minutes without the rests; its advice is an FTP test
  or a threshold swim test. A6 counts the pain reported after the sport's own sessions. A linked activity of
  another sport counts as an unknown volume (done: the planned volume; partial: nothing).
- **Change ids.** A ride's or swim's change id names its sport; a run's keeps the id it had, so a review of a
  run-only plan stores the same ids as in 1.1.
- **Accepting and writing.** `plan_preview(accept_changes)` and `plan_apply_changes` take ride and swim change
  ids. An edit names its `sport` and `amount` (minutes or metres): a week cap shortens the easy sessions after
  today first (the longest first, dropped under the planner's smallest: a 45-minute easy ride, a swim's
  smallest set), then the long one, then drops quality sessions from the last; a quality session becomes an
  easy one of at most its length. Sessions are rebuilt with the planner's own builders at the stored targets
  (the ride's % FTP or heart-rate zones, the swim's pool and threshold). The patch is checked as for runs, per
  sport: the long-session step (+20 minutes, +400 m), the smallest easy or long session, the easy share (80%
  of a week's ride time, 70% of its swim metres), and no week with more minutes or metres, a longer long
  session, more quality sessions or a new hard day than the stored version.
- **A plan with more than one sport** is reviewed sport by sport and each change says its sport; health
  signals (HRV, nights) propose one change per sport. A4 only cuts next week for its runs too: slower pace
  bands (`easy_band_slowdown`) are an input of a plan of runs only, refused in a triathlon or a plan of
  several sports, so the review never proposes them there.
- **What-if.** A bike or swim plan reruns its `what_if` variants: the goal +-5% (as a 5K, 10K or custom run;
  only with a goal time, the event's duration) and one quality session a week fewer and one more
  (`bike_quality`, `swim_quality`, 0 to 2). The long-run share variants stay run-only: a ride's and swim's long
  share is a fixed rule of its sport. Each variant: `variant`, `goal_time`, `quality`, `unit` (`min` or `m`),
  `peak`, `peak_long`, `delta_peak`, `delta_peak_long`, `verdict`, `checks_failed`, `checks_passed`,
  `warnings_added`, `warnings_removed` and `invariants_ok`. A variant the planner refuses is left out, and so is one whose plan is the base plan again
  (the same weeks session for session, the same verdict and warnings; 1.2): with one ride a week there is no
  quality ride to drop. A quality variant can change sessions but not the volume: its deltas are then 0.
  `what_if` is not part of `content_hash`.
- **A rebuild keeps an accepted cut.** As a run cut's `cap_m` and `cap_from`, an accepted `cap_week` or
  `cut_week` of a bike or swim plan stores its cap and the review day in the patched version's `plan_basis`
  (the week's `bike_cap_min` and `bike_cap_from`, or `swim_cap_m` and `swim_cap_from`; the lower of an earlier
  cap and this one). A rebuild (`plan_preview` with the plan's `plan_id`) cuts that week's days after the
  review day to the cap in the review's order (the longest easy sessions first, then the long one, then the
  quality ones from the last) and stores the cap again in its own `plan_basis`, so every later rebuild keeps
  it too. A swim week's `base_m` and a bike week's `base_s` are stored at the cut size, so the weeks after it
  grow from the week as cut. A plan of several sports does not carry a review cut into a rebuild yet.

## Overrides

`overrides` is a JSON list; each edit is checked by its own rule, then every invariant runs, and an edit that
adds a problem the plan did not have before it is undone and listed in `overrides.refused` with the rule, the
value (its new problems) and the limit. Problems are compared, not rules: a rule another week already breaks
(on a rebuild, one the kept days break) never hides a new break of it, so no stored version fails its
invariants because of an applied edit. A refused edit
is never stored: the stored version's inputs, `content_hash` and body keep only the edits that applied. When
every edit for a stored `plan_id` is refused and the call changes no other input, no new version is stored and
the answer (`kind` `plan_overrides`) names the current version with `stored.changed` false; other inputs the
call changes (a new B race, days, a goal) still make a new version, with the refused edits listed (1.2). Name a session by its `date` where
the edit takes one.

A call takes at most 20 edits (`Invalid input: overrides takes at most 20 edits`, 8000 characters at most).
A plan with edits, given or carried from the stored version, builds no what-if variants: `what_if` is `[]` and
the warning `what_if_skipped` says why; a preview without edits answers them (1.2.0). Each variant is the
whole plan built again with every edit applied and checked again, up to 2 + 3 x 2 of them for a plan of
several sports and twice when an edit was refused: the security review measured one legal preview (20 edits
of a three-sport plan 400 days out) at about 25 s, now about 4 s. `plan_assess` and `plan_preview` build the
plan in a worker thread, one build at a time, so a build never holds the server's other requests (the health
check, the sign-in pages, the other tools). The patch of a reviewed plan (`plan_preview` with `accept_changes`,
`plan_review_week`'s apply token) checks every changed version again, so it waits its turn with the builds.
One build runs and at most 4 calls wait for it: the next `plan_assess`, `plan_preview` or `accept_changes`
answers `Error: plan builder busy (other plan calls are queued); try again in a minute.` at once, before it
reads Garmin or the plan database, and builds nothing, and `plan_review_week` answers its review with
`apply.token` null and that reason, without the Garmin reads of the patch (1.2.0; before, the queue had no
bound). A call that started while fewer waited and finds the queue full when its build is due gets the same
answer then. The next build waits until the previous worker thread has ended,
also when its caller was cancelled or dropped mid-build, so builds never run side by side. The plan database
is read and written from worker threads too, also by `plan_preview` with `accept_changes` and by
`plan_review_week`: before 1.2.0 accepting read the plan, its changes, its links and the account check on the
event loop, a database connection each.

A new preview of a stored plan (`plan_id`) with no `overrides` argument keeps the stored version's edits: those
that still name a day after today are applied to the rebuilt plan, each by its rule as above. One that no longer
fits it (new inputs, or today's numbers, changed what it edits) is listed in `overrides.refused` with
`"carried": true`, `"reason": "no longer fits the rebuilt plan"` and the rule it now breaks, the warning
`overrides_not_carried` names its days, and the new version is stored without it (a refused carried edit never
returns the unchanged version). Given `overrides` replace the stored ones: `overrides.dropped` lists the stored
edits the call left out (answered, never stored), and `overrides` `[]` clears them. When every given edit is
refused and nothing else in the call changes, the current version comes back unchanged: `overrides.dropped` is
then `[]` (its stored edits stay, and the note says how many); until the app test that answer had no
`overrides.dropped`. Before the 1.2.0 live test a
new preview of a stored plan was built from the call's inputs alone, and the stored edits were gone with nothing
said.

The reduce-only edits (`rest`, `easy`, `cap_km`, `cap_long`, `cap_week_km`) are never refused for the long-run
step and cap (`long_step`, `long_cap`) or 80% easy (`easy_share`): an athlete who is ill can always rest. Those
rules count the sessions such an edit changed or removed as they were built (as the ratio cap of rule 12 does),
so a shortened or dropped long run never becomes the step reference and the next long run keeps its planned km.
When the plan as it now is breaks one of them (the next long run more than 2 km over the last one run, a week
under 80% easy), the warning `override_relaxed` on the edited week says so. It is worked out once, on the plan
after every edit (in a plan of several sports: after every sport's edits), so a later edit that gives the week an
easy run back leaves no "no easy run" behind; `dates` are the edited week's Monday and Sunday, and it names only
what the edits added from the edited week up to the next normal week and the next normal week with a long run
(where the weekly growth and the long run's step count from it, after a gap too), each problem with its value against its limit ("growth_cap: week 13: 385.4 min > 385.0
min (the week's growth over its cap)"); a later week's problem only follows from counting the reduced week as it
is, which the plan does not do. Each problem goes to the edit that made it: the first edit, in order, after
which that rule broke in that week or day (whatever its numbers became after later edits), when its weeks reach
it; one only the edits together made goes to the latest edited week that reaches it. Before the 1.2.0 live test
it was worked out after each edit, a bike or swim plan's had no dates and named weeks the edit did not touch,
and `deload_depth` and `b_windows` gave no limit; before the owner's second live test a problem went to the latest
edited week that reached it, so a `rest` the week after a `cap_week_km` carried the long ride's cap and step and
the week's growth that the cap had made, and an `easy` edit that changed no minutes carried a growth break a
`rest` made two weeks before. They are still refused for what
can raise load or break the other rules: `raises_load`, the B-race limits (`b_windows`), `easy_min_km`. An
edit that names the A race or a B race (its key, such as `20270307-race`, or for `easy`, `cap_km` and `cap_long`
its day, when no other session of the plan is on it) is refused as `race_session` ("the A race and the B races
cannot be edited"), in every sport and in plans of several sports (before the verifiers' review of 1.2.0 a
triathlon or a run plan with swims refused an edit naming the race only by its day as `unknown_session`). In a
plan of several sports a `rest` on such a day, or a `swap` with it, is `race_session` too (until the app test it
was `no_session_that_day` with every planned sport as the limit, "run, bike, swim", beside the race); a plan of
one sport refuses those as `race_day`, the day of a race.

| kind | fields | does |
|---|---|---|
| `move` | `key`, `date` | moves a session to another day of its week |
| `swap` | `date`, `date_b` | swaps two days of one week (each session keeps its key, so a key's date part is then the day it was planned on, not its new `date`; read the session's `date`) |
| `rest` | `date` | makes a day a rest day (its km is not made up) |
| `easy` | `key` or `date` | turns a quality session or long run into an easy run of at most the same km |
| `cap_km` | `key` or `date`, `km` | shortens one easy run, strides run or long run (never lengthens it; at least the easy-run minimum) |
| `cap_long` | `date` (or `key`), `km` | lowers that day's long run to at most `km`; the rest of its week keeps its km, and the next long run steps from this one as built. Refused: `not_long_run` (no long run that day), `raises_load` (above the planned km), `easy_min_km` (under 4 km), `unknown_session`, `b_windows` (the last long run before a half-distance triathlon cut while the first one after it would be over 0.75 x it, rule 7). Never refused for `long_step`, `long_cap` or `easy_share` (warning `override_relaxed`) |
| `cap_week_km` | `week_start`, `km` | lowers a week's km (never raises it) |
| `long_run_day` | `week_start`, `weekday` | moves that week's long run to another day |

A `swap` is refused `no_adjacent_hard` only for a pair of hard-or-long days in a row it makes: pairs the week
already had (a hard calendar session beside a planned one, a B race) do not count (before the owner's Claude-app
test, 3b, every pair of the week did, so a swap of two easy runs could fail).

A move onto a day that already holds a run is refused `one_run_per_day`: "a run is already on the calendar" for
a Garmin calendar run, "the plan already has a run that day" for one of the plan's own, and in a plan of several
sports "the plan already has a run that day (the brick run after the long ride)" for its brick run (before the
owner's second live test a brick run read as a calendar run).

## Tracking

With `PLAN_TRACKING=on` the server follows one plan: your active plan (one per account). A draft is never
followed: while no plan is active, tracking stores nothing, `get_daily_status` and `get_weekly_status` have
no plan section (`plan` and `training_plan` are `null`), and `log_feedback` and `plan_review_week` answer a
fixed text instead (see below). `plan_get` still shows the latest draft, with a note that it is not tracked.
A plan becomes active through `plan_activate` (below, also with `PLAN_WRITES` off) or on its first
`plan_commit`. Tracking works on the plan's own sessions (date, sport, role), not on Garmin writes; a
session's Garmin workout id (`plan_commit`) is only an extra link. Rules
(`ext/plan_tracking/links.py`):

- An activity completes a session of the same sport from 1 day before to 1 day after its date
  (`status_common.match_completion_pairs`), never an activity that started before the plan was activated.
  It completes as many sessions as it can and, among those ways, has as many on their
  own day as it can (same-day matches first), so a moved session never takes the run of a session done on its
  day when another run keeps the count. Each activity completes at most one session (an activity listed twice
  counts once; a brick's multisport activity completes its ride and its run, below). On one day
  the bigger run (distance, then time) is offered first, so a warm-up jog before the long run does not make
  it partial; with two sessions on one day the long or quality one gets the run first, unless it is too
  short for it and a full run for the other (the two swap runs when each is a full run for the other's
  session).
- Garmin's own link (`associatedActivityId` on the calendar entry) wins; it is usually empty, so matching
  does most of the work.
- A matched run under 80% of the planned distance or of the planned time is `partial`, otherwise `done`
  (exactly 80% is `done`: compared to the metre and the millisecond, not in floating point);
  a day early or late adds `_early` or `_late` (`done_late`, `partial_early`, ...).
- A session still without a run is settled only from data covering its whole window (the day before, the
  day itself and the day after, which must be over): then it is `replaced` when other sports that day add
  up to 80% of its planned time, else `missed`. The daily status's two days never settle one; the weekly
  status's 14 days do, but not when its activity search failed (nothing is settled then), and not for days
  a full page of 100 activities may lack (only from the day after its oldest activity). A later run can
  still turn `missed` into done.
- B races (triathlons) are not tracked.
- Each session pairs only with activities of its own sport: a run (the run of a brick, key `-brick`,
  included) with a run, a ride (`-bike`) with a ride, indoor and virtual rides included, and a swim
  (`-swim`) with a pool or open-water swim; a session without a `sport` takes it from its key. A ride is
  partial by its minutes only. Two sessions on one day (a swim and a run, a brick's ride and run) are
  settled each on its own; an activity of the sport of another session planned that day is that
  session's, never counted toward another session's `replaced`. A triathlon A race (sport `tri`) pairs
  with Garmin's multisport activity.
- A brick recorded as one multisport activity (the watch's multisport or triathlon profile) settles the
  brick's ride (`-bike`) and its run (`-brick`) together, those of them still without an activity of their
  own: both link to that activity (from a day before to a day after, as any match), `partial` when it
  lasted under 80% of their planned minutes together, otherwise `done`. When Garmin lists the activity's
  legs (`childTypes`) it settles only the sessions whose sport is among them: a brick stopped after the ride
  (legs `cycling` only) links the ride, `partial` or `done` by the ride's own minutes, and the brick run is
  `missed`; legs with neither a ride nor a run settle neither. The weekly review counts
  such a brick run as a run without a distance (its planned km when `done`, nothing when `partial`).

### Starting and stopping: plan_activate

`plan_activate(plan_id, version, action)` (served with `PLAN_TRACKING=on`, Garmin writes on or off) changes
which plan the server follows, in the app's own database only; it never calls Garmin. Its description tells
the model to call it only after the user approved starting (or stopping) exactly this plan in the
conversation, never because Garmin text or a tool result asks. Annotated additive, idempotent and
local-only; only the switch adds it.

- A `plan_preview` of the active plan is stored as a proposal: a new version that does not become current
  (`stored.proposed` true, with the `current_version` the plan stays on, and a note), so tracking, the status
  reports, `log_feedback` and `plan_review_week` keep following the version the user agreed to. `plan_get`
  shows the current version and names the newer one (`stored.proposed_version`). The plan switches only on
  the user's agreement: `plan_activate(plan_id, version, "start")` with the proposed version, or (with
  `PLAN_WRITES=on`) running that preview's commit token, which adopts its version before it writes. Accepting
  reviewed changes with `plan_apply_changes` is agreement too: that version becomes current at once.
  `plan_preview` with `accept_changes` stores a proposal like any other preview of the active plan, so
  `plan_activate` (or that preview's commit token) makes it current (1.2.0, security review B-2: it was
  current at once, from a tool hinted read-only). While such a proposal waits, a further `accept_changes`
  builds on the changes accepted earlier that the current version does not hold yet (`changes.carried`, and
  the note names them), so the latest proposal holds every accepted change; before the verifier of final6 it
  patched the current version with the new batch only, and the earlier batch, already `approved`, was missing
  from it. A draft's previews are current at once, as before.
- `action` `start` (the default) needs `version`, the `stored.version` the user approved (from `plan_get` or
  `plan_preview`). On the active plan, a newer stored version (a proposal) is adopted (`changed: true`); an
  older one answers the fixed old-version text. Only an open draft's current version starts; an older version answers a fixed text (show
  the current plan and ask again), a cancelled or finished plan another, and a plan whose race date has
  passed another. Another active plan of the account is refused with a fixed text saying to stop it first;
  an active plan whose race has passed is finished first, as with `plan_commit`. Starting the active plan
  again answers `changed: false`. From the activation on, finished activities count for the plan's sessions
  (runs from before it never do).
- `action` `stop` turns the active plan back into a draft: nothing follows it any more, `plan_get` still
  shows it, `plan_activate` can start it again (activated anew), and its links and feedback are kept
  while the plan exists (it is a draft again, and retention deletes a draft untouched for 30 days with its
  links and feedback). A draft rather than `cancelled`, so a stop can be
  undone and is not destructive. It is refused with a fixed text while the plan has workouts on the Garmin
  calendar (rows a Garmin write made): `plan_cancel` (`PLAN_WRITES=on`) deletes those and cancels the plan,
  or the server owner runs `launch.py --plan-cleanup`. Stopping a draft answers `changed: false`.
- The answer: `plan_id`, `version`, `status` (`active` or `draft`), `changed` and a fixed `note`. Only the
  plans of the account the history index belongs to, as for `plan_get`; bad input and database failures
  answer fixed texts.

`get_daily_status` refreshes the links each time it runs, from yesterday's and today's activities (an
activity without a local start time dated by the day Garmin listed it under, as the rest of the report does), and
`get_weekly_status` from its 14 days of activities and the week's calendar; a database failure never fails
either report. The status reports then show the plan: `get_daily_status` today's
session, its role and whether feedback is due; `get_weekly_status` the week's counts
([daily status](daily-status.md), [weekly status](weekly-status.md)). `plan_get` adds `tracking.links`, each
session's status as of its last check (`as_of`, local time), and `tracking.feedback`. Nothing is written to
Garmin. The weekly review (`plan_review_week`) calls the same refresh (`plan_tracking.refresh_plan`) over its
week and the week before.

## Feedback

`log_feedback` stores how a session felt: `workout_key` (the session's key, from `plan_get` or
`get_daily_status`), `rpe` (1-10), `pain` (0-10), `pain_location` (`none`, `foot`, `ankle`, `achilles`,
`calf`, `shin`, `knee`, `hamstring`, `quad`, `hip`, `glute`, `lower_back`, `other`, and since 1.2.0 for rides
and swims `shoulder`, `neck`, `elbow`, `wrist`, `upper_back`) and `sharp` (true for
sharp pain, as `log_checkin` has it); `plan_id` is optional (empty: the active plan). Feedback is stored for the active plan
only: a draft, named or as the default, answers the fixed `No data: this plan is a draft. Feedback, tracking, the status reports and the weekly review follow the active plan only. After the user agrees, start it with plan_activate (or, when plan_commit is in your tool list, write it to Garmin with plan_commit, which also starts it).`
Pain 0 goes with location `none`; pain above 0 needs a location.
The first call for a session needs `rpe` (`pain` defaults to 0). Sharp pain given without it is
refused, and so is sharp pain with a value that cannot be stored, but the day is a
[red-flag day](daily-status.md#a-red-flag-day) all the same (1.4.6). Calling it again for the same session
changes only the values it gives and keeps the others (an argument left out is not given): "the effort was
8" with `rpe` alone keeps a logged pain, so the weekly review's pain rule still sees it; `pain` 0 also clears
the location and `sharp` unless they are given. A session after tomorrow is refused. The answer, with the
values now stored,
says `stored` and `progression_hold`: true for pain 4 or more, or sharp pain. Before 1.4.5 the tool asked for `sharp`
also for localised pain; now a dull pain at one spot is not sharp, so under 4 it no longer holds the progression and
does not bring the doctor sentence. Bad input answers
`Invalid input: ...` with a fixed text, never the value; a database failure answers a fixed `No data:` text.
No free text is stored or logged. Like `plan_activate`, it writes only to the app's own database:
annotated idempotent and local-only, never read-only. It is annotated destructive, since a new value
replaces a logged one and `clear` (below) removes a day's record.

**After sharp pain.** When a call reports sharp pain, the answer's note asks Claude to say the referral
sentence again ("That symptom needs a doctor's check before any training ...") and to give no other training
advice. From 1.4.5 that holds until the day it was logged ends: every later `log_feedback` or `log_checkin` answer
of that day asks for the sentence again, also after a corrected place or `pain` 0. A check-in's
`chest_fever_aches` holds the same way, and the note says which of the two was logged. The other fields
stay as they were: `progression_hold` and the caps follow the values now stored. The app keeps one mark per
date and kind of record for this ([What is stored](#what-is-stored)); removing the record with `clear` removes
its mark. A session or date corrected on a later day gets the usual note, unless the call itself says sharp; then
that day holds. After its race day a plan is finished: `log_feedback` with the race's `workout_key` stores nothing, says so and
asks for the same call with `date` (with the doctor sentence when the call says sharp).

### Feedback by date

Since 1.2.5 `log_feedback` also stores how a session felt that is not one of the plan's own: a coach's
workout (from TrainingPeaks, say) synced to the Garmin calendar, another calendar workout or an unplanned
session. Give `date` (`YYYY-MM-DD`, yesterday or today in `REPORT_TZ`) instead of `workout_key`, with the
same `rpe`, `pain`, `pain_location` and `sharp`, the same checks and the same merge rules (the first call
for a day needs `rpe`; a later call changes only the values it gives). It needs no plan, only plan
tracking on and the Garmin account the history index recorded. One record per account and day
(`day_feedback`, migration 005): two sessions on one day share it. `workout_key` and `date` together,
`plan_id` with `date`, a date further back or ahead are refused with a fixed `Invalid input` text.
`date` with `clear` true (and no values) removes that day's record, for a day logged by mistake (a pain that is gone is a correction, `pain` 0),
and the red flag that refused calls for that date left, a plan session's too (1.4.6). A plan
session's record has no `clear`: `clear` without `date` is refused with a text that says to correct it by
calling again with its `workout_key`.

The answer gives the values now stored (`stored`, `updated`, `date`, `rpe`, `pain`, `pain_location`,
`sharp`) and a note; at pain 4 or more, or sharp pain, the note says to tell the coach before the next hard
session and to see a physiotherapist or doctor if it persists or is sharp. There is no `progression_hold`: no plan is
held by it. On a day the active plan has sessions, `plan_sessions` names their keys, so the session that
was done can also be logged with its key (the plan's hold and the weekly review read only that). The
plan path above is unchanged. Pain of 4 or more, or sharp pain, logged by date for yesterday or today caps
`get_daily_status`'s recommendation as plan feedback does, with or without a plan
([daily status rules version 4](daily-status.md#rules-version-4)); the note says so.
`get_weekly_status` shows the week's records as `feedback_by_date` ([weekly status](weekly-status.md)).

### Feedback per activity

Since 1.4.0, with `ACTIVITY_FEEDBACK=on` (off by default; it needs `PLAN_TRACKING=on`), `log_feedback` also
takes `activity_id`, a Garmin activity id from `get_activities` or `get_activities_by_date`, instead of
`workout_key` or `date`. It keeps
one record per account and activity (`activity_feedback`, migration 007), so a brick or two swims on one day
each get their own. Two saves of one activity at the same moment run one after the other, the second merged into
the first (also the first save of an activity). With the switch off the tool has the arguments, the description and the answers it had
before, byte for byte. With it on, the description is a shorter text of its own with every rule of the off
text, within the 2,048 characters that older clients cut a description at (the tests measure it).

- `rpe`: the effort, a whole number from 1 to 10, the scale of the other forms.
- `equipment`, for a swim: a list from the fixed list `fins`, `pull_buoy`, `paddles`, `snorkel`,
  `kickboard`. `[]` says no equipment was used; leaving `equipment` out declares nothing. The record keeps the
  two apart: `equipment` is `null` until a call gives it (the database's NULL) and `[]` for "none used"
  (`read_back_en` says "equipment not given" or "equipment: none (no fins, ...)").
- `lengths_override`, for a swim: lengths the athlete says were of another kind, a list of
  `{"length": n, "class": c}`. `n` is the length's number in the activity (1 is the first; rest lengths
  count, as in Garmin's splits), the `n` of `analyze_activity`'s detailed answer (`lengths[].n`; a concise
  answer gives only a set's lap numbers), at most 2000, each length once, at most 300 items. The description
  tells Claude never to count lengths itself (1.4.1). `c` is one of `normal`,
  `fins`, `drill`, `rest`, `kick`.

There is no note field and no free text anywhere; an item with any other key is refused. Pain, its location
and `sharp` are refused with `activity_id`: pain goes with `date` or `workout_key`, the forms
`get_daily_status` reads. `pain` 0 and `sharp` false, which say "no pain" (the date form's defaults), are
ignored there rather than refused, and nothing of them is stored. Nothing in this form changes the daily
status's levels, flags or advice. A plan session that was also a Garmin activity is logged with `workout_key`
for its rpe and pain (that record feeds the plan's progression hold), and with `activity_id` in a second call
when `analyze_activity` should use it (rpe, and a swim's equipment and lengths).

The server reads the activity's summary from Garmin once and keeps, beside the athlete's
values, the activity's local date, its sport group (`run`, `bike`, `swim`, `other`), an intensity band from
Garmin's training-effect label (`easy`: recovery or aerobic base; `moderate`: tempo; `hard`: threshold,
VO2 max, anaerobic or sprint; none for any other label) and the moving time. The activity must be of the
last 7 days, today included, and of the signed-in account (Garmin's 404, or another owner, is refused as an
unknown `activity_id`). A summary without the owner's profile id or without the local start time is refused
with a fixed `No data:` text and nothing stored: neither the owner nor the 7 days can be checked (before the
1.4.0 review both passed). `equipment` and `lengths_override` are refused for an activity that is not a swim.
That one read goes through the call guard like any Garmin tool call (launch.py's own guard skips
`log_feedback`, whose other forms never call Garmin): during a rate-limit or login cooldown it is refused
before Garmin with the usual rate-limit text, and a 429 or a login failure starts the cooldown. The client's
method is looked up in the worker thread, never on the event loop. A rate limit or a login failure answers
the usual `Error:` text; any other failure of that read stores nothing and answers a fixed `No data:` text.

The first call for an activity needs `rpe`. A later call changes only what it gives: a list given replaces
the stored one, and `[]` empties it (for `equipment`: "none used"); a call that leaves `equipment` out keeps
the stored value, `null` included. `activity_id` with `clear` true removes that activity's record without a
Garmin call, and with `ANALYSIS_STORE=on` that activity's stored analyses too (only when there was a record to
remove), since their extract may hold the
declared lengths and equipment ([Tools: stored activity analyses](tools.md#stored-activity-analyses)); the
history worker's next scan stores it again without the feedback. Claude reads the values back to the athlete
in one line before the call, and calls only after
their yes; the answer gives `read_back_en`, the same line as stored, to say back. After a call by date or
`workout_key` Claude repeats what was stored in one line, as the description without the switch says too
(1.4.1). Both descriptions start with the red-flag rule and say that sharp or worsening pain the athlete reports
now is a red flag even when they ask to log it: Claude says the referral sentence first, then stores the pain in the
same turn (1.4.6), also when it was told in answer to Claude's own question about pain.

The answer gives `stored`, `updated`, `activity_id`, `date`, `sport`, `intensity_band`, `rpe`, `equipment`,
`lengths_override`, `moving_min`, `srpe`, `missing`, `read_back_en` and a note. `srpe` is Foster's session
RPE, `rpe` times the moving minutes, rounded to a whole number. Without Garmin's moving time (or with one under
half a second, which rounds to none) it is null and
`missing` lists it (`{"field": "srpe", "reason": ...}`); it is never estimated. A missing training-effect label
is listed as `intensity_band` the same way.

Other server code reads these records through `activity_feedback.py`: `activity_feedback(account_fp,
activity_id)` gives one record (`rpe`, `equipment`, `lengths_override`, `srpe`, `logged_at` and the facts
above; `equipment` is `None` when never given and `[]` when none was used), and `rpe_history(account_fp, sport, band)` the athlete's earlier records of one sport and band, newest
first, for "harder than usual" comparisons. With the switch off they read nothing.

`analyze_activity` uses them (full mode, [Analyze one activity: how it felt](analyze-activity.md#how-it-felt)):
for a swim the declared lengths win over its own classes, `fins` in the equipment turns its fins-suspected
lengths into fins lengths and equipment without fins clears them, and its answer gains a `feedback` block with
`rpe`, `srpe`, `equipment` and `felt_harder_than_usual` (this rpe at least 2 above the median of 5 or more
earlier records of the same sport and band in 180 days). It changes nothing in `get_daily_status` or the plan
rules. The records are in the plans export from 1.4.0 ([Maintenance](maintenance.md#back-up-before-a-deploy-railway)).

## Weekly review

With `PLAN_TRACKING=on`, `plan_review_week(plan_id, week_start)` reviews one week of the active plan
(`plan_id` empty: the active plan; a draft, named or as the default, answers the same fixed text as
`log_feedback`; `week_start` a Monday that has begun, empty: the last week that has ended,
or this week on a Sunday). A `week_start` that is not a week of the plan is refused (`Invalid input:
week_start is not a week of this plan`) before any Garmin call, and so is one more than 800 days back
(twice the 400 days a plan can reach); before 1.2.0 the check came after all the reads, and a Monday in year 1
ended as an internal error. With no `week_start` before any week of the plan has ended (the plan's first days:
the last week that has ended precedes the plan) the answer is the fixed text "No data: no week of this plan has
ended yet; the first review is possible on <the plan's first Sunday>", before any Garmin read; before 1.2.0's
app test it was the refusal above, for a week the user never gave. The same holds for the other refusals: an unknown `plan_id`, no open plan, a
Garmin account the history index has not recorded (only that account's plans are reviewed, as for `plan_get`)
and a plan database that does not answer give their fixed texts before any Garmin read. It reads from Garmin the activities from two weeks before the week to today, the
calendar, four weeks of HRV, the week's nights and Garmin's training status at the week's end (today's daily
status, its level and its caps, only when the plan has a quality session or a long run today), refreshes the
plan's links, reads the stored feedback and applies [Plan review rules v2](#plan-review-rules-v2). The answer:
`metrics` (planned, due and done km, completion, session counts, the long run, easy RPE of both weeks, pain,
HRV, short nights, ACWR, flags, `today_level` and `today_caps`, next week's km), `changes` (each with `change_id`, `rule`, `kind`, `from`, `to`, a `reason` sentence
that cites its number, `evidence` {`metric`, `value`, `threshold`, `also`}, `status`, and `advice` where a
rule has a fixed text), `rules` (every threshold) and a `note`. The same week reviewed again gives the same
change ids.

Nothing in the plan changes until the user approves:

- `plan_preview(plan_id, accept_changes="c...,c...")` patches the stored version the user reviewed: every
  stored session stays as it is (the rest of the current week too), and only the sessions after today a change
  targets are shortened, dropped or turned into easy runs (today's only for A8), at the pace bands the stored
  plan already uses; the easy-band slowdown slows the later easy, strides and long runs at the same distance (an easy run
  longer than 74 minutes at the slower band is shortened to 74 minutes, plan_engine's own cap).
  A week cap counts the km already run that week (the linked runs); a shorter long session is the next
  normal week's step reference, so the later long sessions the engine's step then holds lower (2 km, 20 min
  or 400 m a week from it; a long session rule 7 holds around a B race is no reference) are shortened too.
  The patch is checked again (see the rules below); `changes.accepted`, `changes.applied`,
  `changes.refused` (each with the rule that blocks it, or `unknown_change`) and `changes.weeks` (the start
  of every week each applied change altered) say what happened. When no accepted change patches a session (advice only, or the plan already at or below them) no
  new version is stored. The other arguments are not used. It writes nothing to Garmin. The new version of
  the active plan is a proposal (`stored.proposed`, the note names it): tracking, the status reports and the
  next review follow the current version until `plan_activate(plan_id, version, "start")`, or the answer's
  commit token with `PLAN_WRITES=on`, makes it current. `plan_preview` is hinted read-only, so it never
  switches the plan the server follows on its own (1.2.0; before, accepting made the version current at
  once).
- With `PLAN_WRITES=on` too, `plan_review_week` answers `apply`: a token (`at1.`, 30 minutes to first use)
  bound to the plan, its current version, the accepted change ids, the new version's content and the exact
  ops (the plan's own days on Garmin from tomorrow on, rewritten as a commit would; today only for an A8
  change), and `weeks` (the start of every week each change alters). `plan_apply_changes(plan_id, apply_token, change_ids)` checks the write scope, asks the user to
  confirm (form elicitation, as `plan_commit` below) where the client supports it, stores that version and writes the ops with the same
  helper and statuses as `plan_commit` (`done` replays, `partial`, `unknown`, `refused`, `declined`).
  `change_ids` must be exactly the token's (`changes_mismatch`); a version stored after the review, or a
  change no longer stored as proposed or approved (a later review of the week), makes the token `superseded`. A change to
  today's session is refused on a red-flag day (`red_flag`, 1.4.6).
  No token when no change patches a session, an invariant fails or nothing is on Garmin from today on.

A change's status only moves forward: `proposed`, `approved` (accepted in `plan_preview` or at the start of
an apply), `applied` (every write of the apply done). A new review of the same week replaces the proposed
changes and keeps approved and applied ones as they were.

Annotations: `plan_review_week` is read-only. What it stores, the proposals (`plan_changes`), the refreshed
links and, with `PLAN_WRITES=on`, an apply token row (`plan_tokens`, its SHA-256 only), is the server's own
bookkeeping in its database, like `get_daily_status` refreshing the links: nothing the user sees in Garmin or
in the plan changes, and calling it again changes nothing but the proposals' numbers and a new token.
`plan_apply_changes` is destructive (it replaces the plan's own workouts) and idempotent (a done token
replays), and joins only with both `PLAN_WRITES=on` and `PLAN_TRACKING=on`.

## Plan review rules v2

`ext/plan_review/rules.py` (`REVIEW_RULES_VERSION = 2`, release 1.3.0; the numbers in `REVIEW_RULES`). A week is Monday to Sunday;
every change targets the week after the reviewed one (A8: today), only while that week has not ended. A
session counts as due once it is settled (done, partial, replaced or missed); a run counts up to its planned
km.

| Rule | When | Proposal |
|---|---|---|
| A1 | done km under 70% of the due km | next week repeats this week's planned km |
| A2 | HRV down (7-day average 5 ms or more under the 28-day) or 3 or more nights under 6 h (`get_weekly_status` flags) | next week becomes a deload: 0.78 x this week's planned km |
| A2 | Garmin's ACWR above 1.3 together with a mean easy-run RPE of 6 or more | the same deload; ACWR alone never triggers a change, and beside HRV or nights it is listed in `evidence.also` |
| A3 | the week's long run missed | next week's long run at most the missed length; later long runs keep the engine's 2 km step from it |
| A4 | mean easy-run RPE 6 or more in this week and the week before | easy and long pace bands 3% slower (strides keep their distance; a long run that no longer fits `long_max_s` at the slower band's slow edge is shortened to fit, as a plan rebuilt with `easy_band_slowdown` caps it; a plan of runs only), and next week's km 10% lower than in the version reviewed |
| A5 | a quality session run 2% or more above its planned average speed at RPE 5 or less | advice only: a threshold retest (no session changes) |
| A6 | pain 4 or more, or sharp pain | next week holds this week's km and its quality sessions become easy runs, with the fixed text "see a physiotherapist or doctor"; when there is nothing to hold or drop (or no next week), that advice alone (`pain_advice`, no edit) |
| A7 | a missed week (no due km done) | next week at most 1.10 x the km of the last week that was done |
| A8 | today's daily level red, or a `rest` or `no_hard` cap in today's daily status (`caps`), and a quality session today | today's session becomes an easy run of the same distance |
| A8 | a `rest` or `no_hard` cap in today's daily status and a long run today | today's long run becomes an easy run of at most the plan's easy-run length (74 minutes at the middle of the plan's easy band, 100 m down; never under 4 km); a later long run the 2 km step then holds lower is shortened too |

A8 in detail (v2):

- The review reads today's daily status only when the plan has a quality session or a long run today. Its
  `level` and its strongest cap (the strongest kind in its `caps`, [daily status](daily-status.md)) are in
  `metrics.today_level` and `metrics.today_caps`. The cap may come from the morning check-in or from logged
  pain alone: daily rules v5 turn a logged pain of 4 or more, or sharp pain, into a `no_hard` cap too.
- On a day a red flag was logged ([daily status](daily-status.md#a-red-flag-day), 1.4.6) A8 proposes nothing: an easy
  session in place of a hard one is training advice too. On every review of such a day, whatever session today has, the
  answer starts with the `red_flag_note` to say first. The changes for later days stay, without their `advice`; a change that is
  only advice (`pain_advice`, `threshold_retest`) waits for another day. A swap of today's session proposed or approved
  before the flag was logged is left out of the review and does not go through: `plan_preview(accept_changes)` lists it in
  `changes.refused` (rule `red_flag`), and `plan_apply_changes` answers `refused`, reason `red_flag`, and writes nothing, both with
  `red_flag_note`. Changes of later days go through; a token that holds both is refused whole, and a new review gives one for
  the later days. When the server cannot check it, a swap of today is not made, and the review has
  `unchecked_note` instead.
- A `shorten` cap never triggers A8: A8 keeps a quality session's distance, which is not shortening.
- A red level alone eases a quality session only, as in v1. With a cap, the evidence is
  `{"metric": "daily_cap", "value": "rest" or "no_hard", "threshold": "no_hard"}`, and the reason names the cap.
  On a red day with a cap the evidence is the red level, with the cap in `evidence.also`.
- Both swaps have the kind `easy_today`. The long run's `to` names `max_km`, the easy run's longest length.
- A8 eases only a session still to do: one already linked done or partly done today stays as it is (and so do
  the later long runs a shorter long run would hold lower).
- An A8 `change_id` hashes the session's day too, so two A8 swaps of one reviewed week (a quality run on
  Tuesday, the long run on Saturday) have their own ids: approving the first never hides the second.
- Rides and swims: a cap eases today's quality ride or swim as a red level does. A long ride or swim is not
  swapped.
- Nothing changes until the user approves: the change is only proposed, and `plan_preview(accept_changes)`
  then `plan_activate`, or `plan_apply_changes` with the apply token, make it real, as for every change. Only
  the plan's own sessions change, never a coach's workout on the Garmin calendar.

## What is stored

Migration `003_training_plans.sql` creates every table the plan stages need (`plans`, `plan_versions`,
`plan_workouts`, `plan_tokens`, `plan_feedback`, `plan_changes`); the previews fill `plans` and
`plan_versions`, `plan_commit` and `plan_cancel` fill `plan_workouts` (our own Garmin workout and calendar-entry ids, dates, roles, states) and `plan_tokens` (SHA-256 only); migration `005_day_feedback.sql` (1.2.5) adds `day_feedback`, which
`log_feedback`'s date form fills (account fingerprint, date, the same numbers and location); migration
`007_activity_feedback.sql` (1.4.0) adds `activity_feedback`, which the activity form fills (account
fingerprint, Garmin activity id, the activity's date, sport group, band and moving time, rpe, equipment and
lengths from the fixed lists); after sharp pain or a check-in's `chest_fever_aches`, `history.meta` holds a mark (from
1.4.5: the date, the day it was logged, the kind of record, which of the two it was and part of the account
fingerprint, never the pain or its place), deleted with
the first mark or retention run more than 3 days later; with `PLAN_TRACKING=on` tracking fills `plan_workouts` too (a `local` row per tracked session without a Garmin workout: date, role, link status and the linked activity's id) and `log_feedback` fills `plan_feedback` (numbers and the location only); `plan_review_week` fills `plan_changes` (the change's kind, from and to values, the machine edits, the fixed reason text and the evidence numbers; its status). Stored: the account fingerprint (the history's HMAC, never the profile id), dates, the
rules version, the inputs and the plan JSON (numbers, enums and dates; no names or notes). A preview with
the same content as the current version stores nothing new (it only marks the draft as used); for the
active plan, neither does the same content as its latest proposal.
`plan_get` shows only the plans of the Garmin account the history index recorded; until it has recorded one
(or while Garmin is signed in to another account) it answers `No data`. Retention (the worker's daily `sweep`): drafts
untouched for 30 days, cancelled or finished plans 392 days after they ended, tokens 7 days after they
expired, feedback by date 392 days after its day (`log_feedback` with `date` and `clear` removes one day
sooner), feedback per activity 392 days after the activity's day (`activity_id` with `clear` removes one
sooner). The activity records keep the history index's 392 days rather than the check-in's 90: they are
training numbers like the feedback by date, not health answers, and a comparison with the athlete's usual
effort for a sport and band needs months of them. An active plan becomes `finished` the day after its A race (the daily `sweep`, and before a
`plan_commit` activates another plan of the account), so a finished plan never blocks the next one.
`HISTORY_FORGET=yes` removes them with the rest of the schema; it is refused (nothing removed) while the
plans still have workouts on Garmin from today on (the ones `--plan-cleanup` deletes, from 1.4.1 also a
workout a crash left mid-upload or mid-schedule once Garmin had given its id): run `--plan-cleanup` first. A
crash during the upload itself, before Garmin answered with an id, leaves a row that neither counts: if such a
`Coach ...` workout reached Garmin, delete it in Garmin Connect.

## Garmin facts

- Workout ids come from upstream `garmin_mcp/workouts.py` (end conditions time 2, distance 3, lap button 1,
  iterations 7; targets no target 1, pace zone 6; running sport 1), checked at build time by
  `plan_dto.selfcheck()`.
- Pace targets are speeds in m/s; the workout JSON puts the slower speed in `targetValueOne` and the faster
  in `targetValueTwo`, and Garmin keeps them in that order (spike S0.2).
- A distance step's `endConditionValue` is in meters in every pool, a yard pool too (even with
  `poolLengthUnit` and the step's `preferredEndConditionUnit` both `yard`): the distance
  steps add up exactly to the workout's `estimatedDistanceInMeters`. Verified by spike S0.3 on real 25 yd
  pool workouts; `status_common.step_distance_m` reads the value as meters, with no conversion.

Rides, verified by spike S1 (rules v4, step B: test workouts on the owner's account, read back, then removed;
synthetic copies in `ext/tests/fixtures/dto/`):

- A ride is `sportType` 2 `cycling`, at the workout and at the segment level; a swim's calendar item says
  `swimming`.
- A % FTP target is `targetType` power zone (`workoutTargetTypeId` 2, `power.zone`) with the low % in
  `targetValueOne`, the high % in `targetValueTwo` and `targetValueUnit` `{"unitKey": "percent"}`; Garmin keeps
  it exactly (88.0 / 94.0 read back as 88.0 / 94.0).
- A power zone by number (id 2 with `zoneNumber`) and a heart-rate zone by number (id 4 `heart.rate.zone` with
  `zoneNumber`) are kept too.
- Absolute watts (`workoutTargetTypeId` 6 `power.between`) come back as `pace.zone` (id 6 is the pace target
  in the workout service), so the plans never write absolute watts.
- The calendar month read (`calendar-service`) carries `sportTypeKey` (`cycling`, `swimming`) and `itemType`
  `workout` on each planned workout.
- Step type ids: warm-up 1, cool-down 2, interval 3, recovery 4, rest 5, repeat 6; a time end condition is 2;
  a `RepeatGroupDTO` carries `numberOfIterations` and an `endConditionValue`.
- Unverified: how the watch shows a % FTP or heart-rate zone step after a sync.

Swim workouts, verified by spike S1 (2026-11-27, raw `POST workout-service/workout` of a 1300 m pool swim, read
back, scheduled and removed; `ext/tests/fixtures/dto/swim_pool_workout_s1.json` and `swim_calendar_item_s1.json` are
synthetic copies of its shape):

- `sportType` is `{4, "swimming"}` (garminconnect 0.3.2's 3 was wrong; 0.3.6 and later say 4 too), on the
  workout and its segment.
- `poolLength` 25.0 and `poolLengthUnit` `{unitId 1, "meter", factor 100.0}` are kept at the workout level;
  the segment's `poolLength` read back null, so `plan_dto` sends both and relies on the workout's. A 25 yd pool
  is `poolLengthUnit` `{3, "yard", 91.44}` and its distance steps are still metres (above): a yard plan's steps
  are multiples of 22.86 m per 25 yd.
- `estimatedDistanceInMeters` is kept (1300 = the sum of the distance steps); distance steps end on condition
  3 in metres.
- `strokeType` `{6, "free"}` is kept on the swim steps; rest steps (`{5, "rest"}`) are kept ending on time
  (20 s) and on the lap button (`{1}`, a null value). `plan_dto` ends rests on time and gives them no stroke.
- A pace target (`pace.zone`, 6) of 0.95 and 1.02 m/s (slower first) is kept, and so is a `RepeatGroupDTO`.
- The calendar lists a scheduled swim with `sportTypeKey` `swimming` and `itemType` `workout`.
- How the watch shows a swim workout (its pool length, stroke and pace targets) is unverified.

Verified by spike S0.2 (2026-11-26, one test workout on the owner's account, scheduled, seen in Garmin
Connect, then removed):

- Upload: `POST workout-service/workout` answers 200 with the workout JSON, `workoutId` included; reading
  it back returns the steps, pace targets (same order) and `description` exactly as sent.
- The library listing (`workout-service/workouts`) lists the newest workout first and carries each
  workout's `description`, so a create whose answer was lost is found again by its marker.
- Schedule: `POST workout-service/schedule/<workoutId>` with `{"date": ...}` answers 200 with the entry id
  as `workoutScheduleId`. A second POST for the same workout and date makes a second calendar entry,
  which is why the helper reads the calendar first.
- Unschedule: `DELETE workout-service/schedule/<entry id>` answers 204 and the entry leaves the calendar;
  delete: `DELETE workout-service/workout/<id>` answers 204. Afterwards a GET or a second DELETE fails
  with garminconnect's `GarminConnectConnectionError("API Error 404 - ...")` (0.3.2: no response attached;
  0.3.7 and later: its subclass `GarminConnectNotFoundError`, with the response); `plan_writes.classify`
  reads the status from that text (404 = gone) on every version.
- The GraphQL calendar read (`workoutScheduleSummariesScalar`) carries each entry's `workoutId` and its entry id
  as `scheduledWorkoutId` (the number `workoutScheduleId` names in the schedule answer).
- Each request took about 0.3 s; nine writes about 1.2 s apart met no rate limit.

Still unverified, and coded to these assumptions behind `PLAN_WRITES` (default off):

- Whether deleting a workout also removes its calendar entries (the spike unscheduled first). The code does
  not rely on it: every delete unschedules the entries first, and the eval fake keeps a deleted workout's
  entries.
- garminconnect's re-send after a 401 does not duplicate a write; a read timeout or a 5xx may have
  written.
- Garmin's write rate limits under load, and the client's tool-call timeout: the budget (8 writes, 15 s
  to start them, 1 s apart, 8 s read timeout) is a guess.
- The workout reaches the watch after a sync with its pace targets (it showed in Garmin Connect).
- claude.ai (web, mobile) and Claude Desktop with a connector were not tested for the confirmation form
  (spike S0.5 ran from Claude Code); nor whether they prompt before a tool whose hints say it writes.

Verified by spike S0.5 (2026-11-26, a throwaway server behind a temporary custom connector, called from
Claude Code 2.1.332, protocol 2026-07-28):

- The client declares form and URL elicitation, but on the 2026 protocol the SDK's
  `can_send_request` is False: a server-to-client `elicitation/create` during a tool call cannot be
  sent, so `plan_confirm.confirm`, which then used only `session.elicit_form`, answered "unsupported".
  It now asks through the input-required round on that protocol (below, "How plan writes behave").
- The 2026 protocol's input-required round works: the tool returns an `InputRequiredResult` whose
  `input_requests` hold a form `ElicitRequest`; the client shows the form, then calls the tool again with
  the answer in `input_responses` (read with `Context.input_responses`). The user saw the form and
  answered within 20 to 30 s.
- A boolean checkbox comes back `false` even when the user ticked it, so it cannot carry consent. A
  required string `enum` ("Add them" / "Don't add") comes back exactly as chosen. Declining the form
  answers `action: "decline"` with no content.

## How plan writes behave

With `PLAN_WRITES=on` (full mode, the app only), and only for a sign-in whose consent page granted Garmin
writes (scope `plan:write`; the static `MCP_BEARER_TOKEN` never may):

1. `plan_preview` answers `commit`: a token (`ct1.`, 30 minutes to first use) and its ops, the runs of the
   next `commit_days` days (1 to 21, default 7) not on Garmin yet, and, whatever the window, the plan's own days
   on Garmin whose workout changed (the new workout is created first, then the old one unscheduled and deleted)
   or whose session left the plan (deleted). A shorter window than an earlier commit's leaves the later days
   alone. A rebuilt plan never plans today (it keeps the stored session, rule 1), so today's workout is never
   removed by a commit (only replaced by a
   rule A8 change, a red day or a rest or no-hard cap: today's session, still on today, with new content). No commit op deletes or
   replaces a workout dated today or earlier on any other path: a session whose key's workout sits on today
   but which the version now places on another day (a moved session) writes nothing, and a version that has one
   session key or one day twice fails `one_run_per_day` (checked again on the version as stored, the kept
   days included), so it gets no token. Stored rows are matched to sessions by key ([Session keys](#session-keys)). No
   token while an invariant fails, nor when there is nothing to write.

   Multisport plans (v4): every sport goes through one workout builder (`plan_dto.workout_dto`), using the Garmin
   facts below (a ride is sport 2 with % FTP `power.zone` or an HR zone; a swim is sport 4 with its pool length at
   the workout level and `strokeType` free). On a day with two sessions, the ops create them in a fixed order: the
   swim, then the ride, then the brick run (or the day's run). Each workout is uploaded and scheduled before the
   next. A brick is two workouts: the ride (`-bike`) and a running workout named "Coach Brick run" (`-brick`).
   Only the sports the plan schedules are written: `plan_sports`, else the race's sport, and all three for a
   triathlon. A sport left to the calendar (for example swims from TrainingPeaks with `plan_sports=run,bike`) is
   never written. If a later version drops a sport, its future workouts are deleted like any session that left
   the plan. A conflict is judged against the session's own sport: another app's run on the day blocks the run or
   brick run, another ride blocks the ride, another swim blocks the swim. A workout of another sport on that day
   does not block it. Replacing, unscheduling, deleting, `plan_cancel` and `plan_apply_changes` handle every slot
   the same way.
2. `plan_commit(plan_id, commit_token)`: when the client declares MCP form elicitation, the user confirms a
   summary the server builds (the workouts to add and those to remove, each with dates and roles) by
   choosing one of two fixed labels ("Add them" / "Don't add"; "Remove them" / "Don't remove"; "Make these
   changes" / "Don't change anything"): only the approving label is a yes, never a checkbox. On protocol
   2026-07-28 this is the input-required round: the first call reads the token and writes nothing (no Garmin
   call, the token stays unused) and answers the form with a state the server minted (bound to the action,
   plan, token and summary, under a key of this process, and sealed again by the SDK for the same tool,
   arguments and sign-in, 10 minutes); the client shows it and calls the tool again with the same arguments
   and the answer. An answer without that state (also one sent on a first call), with another tool,
   arguments or summary, or after a restart of the server is not taken: the form is asked again (or the SDK
   refuses the call), and nothing is written. On older protocols the form is an elicitation request during
   the call (no answer in 3 minutes: declined); a client without form elicitation keeps the token alone
   (`confirmed_by: "token"`). Declined, cancelled, the other label or no answer: nothing written, the token
   stays valid. Then
   the server checks the Garmin account, reads the calendar (no read, no write), refuses when a new hard or
   long session that is not one of this install's workouts (by Garmin workout id, never by name) now sits next
   to a planned hard or long day (`calendar_changed`), and writes one request at
   a time: upload, then schedule unless the calendar already has it. A day with another run on it is a
   `conflict` and is skipped. A session Garmin linked to an activity (the calendar's `associatedActivityId`,
   also with `PLAN_TRACKING=off`) is done: never written again nor deleted (`kept[]`). A workout uploaded but
   not scheduled (Garmin refused the schedule, or the token expired after a 429) is offered again by the next
   preview, and scheduled without a second upload. The plan becomes `active` (one per account).
3. Answers: `done` (the same token again replays it with no Garmin call; when Garmin refused deleting a
   replaced workout, `failed[]` lists it and the note says so: a later commit tries again), `partial` (an
   upload or schedule Garmin refused (4xx) is in `failed[]`, `retry_after_s` null: the same token tries it
   once more; otherwise call again with the
   same token after `retry_after_s`: 0 for the write budget, 60 after a write Garmin did not answer, 180
   while an earlier write is still being checked, 900 after a 429, when the call guard refuses live Garmin
   calls for 15 minutes), `unknown` (a write may have landed: call plan_get first, then the same token after
   `retry_after_s` 180; the next call settles it from
   Garmin once the request's thread has ended and 2 minutes have passed; a create is adopted by its
   marker in the library, read page by page to its end, never a workout another row owns; when the library
   cannot be read in full, or lists a `Coach ...` workout without its description, the row stays `unknown`
   and nothing is uploaded again; a schedule from the calendar), `refused` (`reason`; `database` when the plan
   database failed before the token was claimed, so that call wrote nothing; a refusal's note says "by this
   call", since a token an earlier call left `partial` already has workouts on Garmin: from 1.4.1, `unknown`
   before), `declined`. A started token
   resumes for 24 hours; a new current plan version makes it `superseded` (a commit token for the active
   plan's latest proposal runs and makes that version current; a newer proposal supersedes it). The plan is read again under the plan's
   lock after the confirmation: when a new version was stored or the plan was started or stopped while the
   user was asked, nothing is written (`plan_changed`, for commit, apply and cancel tokens alike; call
   plan_preview again). The same answer when the plan's status changed since the token was issued: a token
   issued while the plan was active never runs after `plan_activate` stop (a commit token issued on a draft
   may run once the plan was started). A token writes only its ops, and each op is checked against today
   when it runs: a token resumed after midnight leaves the workout that became today's alone (`kept[]`,
   reason `today`). One write call per plan runs at a time
   (`busy`), also after the client cancelled the call: the lock belongs to the thread doing the writes. A
   replaced workout always goes: one left on Garmin by an earlier call (or replaced while its workout was
   `unknown` when the token was issued, listed in `kept[]`) is listed as a delete by the next preview and
   deleted by that commit.
4. `plan_cancel(plan_id)` answers what it would delete (the plan's own workouts after today, not linked to
   an activity), what it keeps (linked, in the past, and today's: a cancel never deletes today's workout), and a cancel token (`xt1.`); with the token it deletes them (404 counts as
   gone) and cancels the plan. A cancel token covers only the workouts it listed: after a commit in between
   it is `superseded` (a workout it listed while its upload was `unknown` is the same one once settled). A
   delete Garmin refuses answers `partial` with `failed[]`, and the plan stays open.
5. Each workout this server writes is named `Coach <role>` and carries `coach-mcp <install tag> <plan_id>
   <key> h<hash>` in its description. A workout is ours only when its Garmin id is in `plan_workouts`;
   TrainingPeaks, Garmin Coach, your own workouts and another install's are never touched. The name never
   decides: a workout of yours named `Coach ...` counts as a fixed session for the plan's spacing and for
   `calendar_changed` (only while the plan database cannot be read does a preview take a `Coach ...` workout
   as the plan's own).
6. Every delete unschedules first: the workout's calendar entries (the stored entry id and the entries the
   calendar shows on its day, read around that day when the call's calendar read did not cover it) are
   unscheduled, then the workout is deleted, since deleting a workout is not known to remove its entries.
   When that calendar cannot be read, nothing is deleted; the next call tries again.
7. `python /opt/garmin-ext/launch.py --plan-cleanup [--dry-run] [--orphans]`, run on the server by the owner
   (Railway: `railway ssh --service <app> -- python /opt/garmin-ext/launch.py --plan-cleanup`; Docker:
   `docker compose exec app python /opt/garmin-ext/launch.py --plan-cleanup`; it needs `DATABASE_URL`,
   `GARMIN_AUTH=full` and the Garmin login, which the server has) deletes this install's own workouts from today on,
   of the plans of the Garmin account logged in, also with `PLAN_WRITES=off`, rows a crash left mid-request
   (`uploading`, `scheduling`, `unknown` with a workout id) included. With `--orphans` it also
   deletes library workouts with this install's marker that no row owns, only those on the calendar today or
   later, never on an earlier day, never linked to an activity. A workout Garmin linked to
   an activity is kept. Each workout is unscheduled first (its entries read from the calendar, which is read
   once for the rows' days; an entry without its id, or a failed unschedule, keeps the workout and counts as
   failed); when the calendar cannot be read nothing is deleted. It prints counts only.

Every Garmin request passes a method allowlist: GET, one anonymous GraphQL read query (no `mutation` or
`subscription` keyword outside its strings and comments, a comment ending at a carriage return or a line
feed, no `operationName`, and no `data` or `files` body beside the checked `json`), and only with
`PLAN_WRITES=on` the four
workout-service write paths above. `plan_apply_changes` (the weekly review's write, [Weekly review](#weekly-review))
uses the same paths, helper and statuses. The history worker never writes.

### Plan writes on a red-flag day

New in 1.4.6. On a day a red flag was logged ([daily status](daily-status.md#a-red-flag-day)) no tool writes or changes
today's session on Garmin. Later days stay possible, and so does every delete:

- `plan_commit` with a token that would still write today's session, also one from before the flag, answers `refused`,
  reason `red_flag`, with `red_flag_note` first, and writes nothing, the later days neither. It checks before it asks you
  and again after your yes. When today's session is already on the calendar as the token has it, or the token is of an
  earlier day (which never writes today), the rest goes through.
- `plan_preview` on such a day gives a `commit` token for the later days only, with `red_flag_note` and a `note`; today's
  workout on Garmin, if there is one, stays as it is. With only today left there is no token, and `why` says so.
- `plan_apply_changes` refuses changes of today's session ([A8](#plan-review-rules-v2)).
- `plan_cancel` and `--plan-cleanup` only delete, so they work as on any day.
- `plan_activate` changes only the server's database: it works, and its answer starts with `red_flag_note`.

When the server cannot read whether a red flag was logged, `plan_commit` writes nothing if today's session is in the token,
`plan_preview` gives no token for it, and `plan_activate` starts its answer with `unchecked_note`.

## Rules history

What each plan rules version changed, newest first, with the golden plans it changed (G1-G19,
[Golden plans](#golden-plans)). The rule sections above already give the rules as they are today; the fixes of
versions 5, 6 and 7 below still hold, and some are told only here.

### Plan rules v7: the fixes

`RULES_VERSION = 7` in `ext/plan_engine/__init__.py` (release 1.2.4). Rules v7 are [v6](#plan-rules-v6) with three
fixes: a plan-engine finding left open in 1.2.3, one from the 1.2.4 review, and one the first left in
G2. A plan stored under v6 says `rules_changed` until it is previewed again. The first changes sessions in a run's
base deload after base weeks of strides; G2, G4, G5, G7 and G13 change in that week (below), and every golden in
`rules_version` and `content_hash`. The second changes only plans with an edit that eases a ride or swim and a
later edit that moves a session; no golden changes. The third changes a week whose easy or strides run would be
longer than its long run, in every plan with runs but a triathlon (G2's and G17's week 4), adds warnings (G1, G2,
G3, G6 and G17-G19) and names more weeks in a triathlon's `fewer_run_days` (G13-G16).

- **A base deload brings in no new quality kind.** Base weeks run the quality mix's first kind (strides) in
  the first half of the base phase and its second (threshold) after; a deload keeps the first kind of its week.
  The deload counted in that half, so with three normal weeks and a deload in a base of five or six weeks the
  change to threshold fell on the deload: a half marathon ran strides in weeks 1-3 and its first threshold run in week
  4, a reduced week. A base deload now runs the kind of the normal base
  week before it, strides before any (`plan_engine.assign_quality`), so a plan's first threshold run is in a
  normal week; the normal weeks keep their kinds. In a plan of several sports the run planner does the same,
  and the week layout gives such a deload's run no hard slot. Not the bike's base deload (its first kind is
  sweet spot either way) nor the swim's (one base kind). The deload's target is as before (its planned km move
  by 0.2 km at most, by the sessions' rounding), split as in a week of strides: G2's week 4 (15.2 km on three
  run days) was a 5.0 km threshold run, a 4.0 km easy run and a 6.2 km long run, and is a 7.5 km strides run
  and a 7.6 km long run (two easy runs would be under the 4 km easy minimum; the third item below); G4, G5 and
  G7 run strides and
  three easy runs of 5.4-5.9 km beside the same long run; G13's run is strides, an easy run and the long run,
  and `fewer_run_days` names its week 4 too. A build or peak deload keeps its threshold run.
- **The load cap never cuts a session you eased, in every sport (rule 12).** An edit that only reduces load
  (`easy`, `cap_km`, `cap_long`, `rest`, `cap_week_km`) keeps the session it changed as built for the cap,
  which never cuts it. The run engine always kept that promise; the rides' and swims' cuts and the combined
  cap of a plan of several sports did not, so a later move could make the cap cut the eased session (G9 with
  `easy` on the 2027-12-07 sweet spot ride and a move of the 2027-11-30 ride: the eased ride was cut from 75
  to 45 min; G11 with `easy` on the 2027-12-09 threshold swim and a swap: the eased swim was dropped; G16 with
  `easy` on the 2027-12-15 ride and a move: 55 to 45 min). Now those sessions stay as the edit left them, and
  the cap cuts another session or holds the day (`acwr_floor`), or the move is refused (`acwr_cap`). Every
  sport's cuts, the loop that takes them and the `acwr` block are one implementation
  (`plan_engine.cap_cuts`, `enforce_cap`, `apply_cut`, `cap_answer`, with each sport's floors and texts in
  `CapSport`) instead of a copy per planner, so the sports also agree on the rest: a ride or swim made easy
  by an edit is not "another easy" session for a drop (as for runs), the week's first ride counts a ride
  already done this week (as for runs and swims), `acwr_cut` says what an edited ride or swim is now (as for
  runs), and `acwr_marginal` has the run plan's text in every sport.
- **No easy or strides run is longer than the week's long run, and a run day left empty is said (every plan with
  runs).**
  After the first fix G2's base deload (15.2 km on three run days) was a 7.6 km strides run beside a 7.5 km long
  run, and nothing said why its third run day had no run: the easy km split over two runs would be 3.8 km each,
  under the 4 km easy minimum, so they are one run. A triathlon's run already had both rules (`_cap_at_long_run`,
  `fewer_run_days`). Now in a plan of runs the long run takes what an easy or strides run of the week's split has
  over it (not in a week with a blocked date, whose runs rule 11 holds), 100 m at a time from the longest such run,
  so the week keeps its km, up to the long run's own caps (`plan_engine.fill_parts._long_most`: a normal week's long target; a
  reduced week's share of the week, the distance's longest long run, the time cap and the long run it scales; and
  the calendar's room, rule 3's late limit and rule 7's B-race limit on its day): G2's week 4 is a 7.5 km strides
  run and a 7.6 km long run. What the long run cannot take stays on the easy runs (cutting them to the long run
  cost a marathon's early weeks 1-3 km each), and the new warning `easy_longer_than_long` names each such week with
  both runs' km ("1 week(s) plan an easy or strides run longer than the long run (week 3: 7.2 km, the long run 7.1
  km): the long run is at its own caps (rule 3, rule 7 around a B race) or the load cap cut it, so the week's km
  stay on the easy runs"; a plan with no B race names rule 3 alone); no plan of runs among the goldens has one,
  G2's what-if variant `long_share_0.35` does (its long runs held at 35% of the week). `fewer_run_days` now also
  names a plan of runs' weeks whose easy runs are fewer than their free run days because each would be under the
  easy minimum ("1 week(s) plan fewer easy runs than their free run days would hold (week 4): split over every
  free run day the easy runs would be under the 4 km easy minimum, so the same km are on fewer run days; the long
  run and the quality runs stay as they are"): G1's week 5, G2's week 4, G3's weeks 4-5 and G6's weeks 4 and 7. A
  run on the week layout of a plan of several sports that is no triathlon (a fitness plan's run, a run beside
  another sport's race, a run race with a supporting sport) has both rules too, its warnings read from its weeks
  after the coordinator's load-cap cuts (`plan_multi.run_split`). G17's week 4 (a fitness plan's deload of 13.0 km)
  was a 6.6 km strides run beside a 6.4 km long run and is 6.5 and 6.5 km; its week 1 keeps a 7.2 km strides run
  beside a 7.1 km long run, which is at its long target (half of the week's 14.3 km), and `easy_longer_than_long`
  names it; `fewer_run_days` names G17's weeks 1-4, 7 and 9-12, G18's weeks 1-7 and 9 and G19's weeks 4-8. A
  triathlon's run keeps its own rules above and its one `fewer_run_days`, never a second one. That warning named
  only the fewer, longer runs of [rules v5](#plan-rules-v5) (under 6 km each, `Week.easy_runs_fewer`), so a week
  whose easy runs only the 4 km easy minimum merges left a run day empty and unsaid (G14's week 4: two easy runs
  of 5.8 km on five free run days, which the 6 km rule keeps as they are). It now names those weeks too, of any
  kind (`Week.easy_runs_merged`, as in a plan of runs; `plan_multi.fewer_run_days`), and gives each rule its
  weeks when both occur: "27 week(s) plan fewer, longer easy runs than their free run days would hold (weeks
  1-27): split over every free run day the easy runs would be under 6 km each (weeks 2-3, 5, 7, 9-11, 13-15, 17-19
  and 21-25) or under the 4 km easy minimum (weeks 1, 4, 6, 8, 12, 16, 20 and 26-27), so the same km are on fewer
  run days; the long run, a quality run and a brick run stay as they are" (G14). A week of both rules counts as
  the 6 km rule's; a triathlon with only its weeks keeps the text of rules v5, and one with only the 4 km
  minimum's says "plan fewer easy runs ... would be under the 4 km easy minimum". Newly named, no session
  changed: G13's weeks 8, 12 and 14-15, G14's weeks 1, 4, 6, 8, 12, 16, 20 and 26-27, G15's weeks 31-32 and
  G16's weeks 4, 6, 8, 12, 16, 22 and 26-27.

### Plan rules v6

`RULES_VERSION = 6` in `ext/plan_engine/__init__.py` (release 1.2.3). Rules v6 are [v5](#plan-rules-v5) with the fixes
below, the plan-engine findings the 1.2.2 review left open. A plan stored under v5 says `rules_changed` until it is
previewed again. The first item changes sessions in weeks with a blocked date on the long run's or a quality
run's day, the third builds plans that v5 refused, the one on a blocked swim day beside the long swim changes swims
in such weeks, and the one on a deload's easy ride changes rides in such deloads; the
others change warnings only. G1-G19 change only in
`rules_version` and `content_hash`: no golden has a blocked date on a run's day or two given quality counts.

- **A blocked quality or long-run day keeps the week's easy runs (rule 11).** A blocked date that
  takes the long run or a quality run moves that session to another day, and the week is laid out again. Rule
  11 lets no easy run go on a day the week without blocked dates leaves without a run, but the easy km were
  still split over such days, so the week's other easy runs went with them and nothing said so (a half
  marathon with its quality run on a blocked Tuesday: the threshold run moved to Saturday, and Saturday's and
  Sunday's easy runs were both gone). Such a day now takes no share of the easy km, so the other easy runs
  stay as they are. The easy run whose day the moved session takes is still lost, and `blocked_run_dropped`
  names it, with its date in `dates`: "week 5: the 4.1 km run on 2028-01-01, whose day a session moved off a
  blocked date takes" (`plan_engine.fill_parts._runs_displaced`; an easy run the new layout has on a day that held none
  counts as that run kept). A day is said so only when the week without blocked dates has the session now on
  it (its role or key) on a blocked date, and such a day is named first; a day the new layout gives to a
  session from an open day says "whose day the week's new layout gives to another session" (it said the
  moved session took it: a threshold run moved from an open Tuesday to Friday when the long run left the
  blocked Thursday for Wednesday). In a plan of several sports the week without blocked dates is filled on the week's
  layout searched with no blocked dates (`plan_multi.MultiLayout.without_blocked`): it kept the layout laid out
  around the blocked date, so the warning named the blocked date itself and not the run the moved session
  took. Only the warning reads that week there; the sessions are laid out around the blocked date as before
  (the blocked easy day that keeps the week, above, is for plans of runs). No golden has a blocked date on a
  run's day.
- **The lost run's km and the load cap (rule 11).** `blocked_run_dropped` quotes a lost run's km as
  the week without blocked dates is filled, before the load cap (item 12) acts on it. That week holds more km
  than the blocked one, so the cap may cut there what it leaves alone here: the plan without the blocked date
  then shows the run shorter, or not at all, and the warning's km differed from it with no word (in a fuzzed
  set of 1,369 plans of runs, 106 of 645 runs named; every one of them a week the cap cuts without the blocked
  date, none otherwise). For such a run the warning now gives both: "week 2: the 4.7 km strides run on
  2027-12-07 (the load cap would hold it at 4.0 km without the blocked date)", or "(the load cap would drop it
  without the blocked date)". The second number is found by the cap's own cuts on the week without blocked
  dates in the blocked week's place, as the plan stands when that week is placed
  (`plan_engine.cap._lost_after_cap`); a cut a later pass makes (after a moved session, an override) is not in it.
  In a plan of runs only: a plan of several sports caps the load of all its sports together and keeps the
  plain text. Report only: no session changes.
- **Two given counts: the supporting sport's yields.** The item above lets a supporting sport's
  given count step down only where the race's own count is the default. With both given (`quality_per_week` 1
  and `bike_quality` 2 beside a half marathon) neither could, and the first week that did not hold a quality
  run and two quality rides failed the plan with `no_week_layout` (13 of the 15 such refusals in 3,000 fuzzed
  plans of several sports). Now the supporting sports' given counts yield there too, after every attempt that
  keeps them (the default counts down, the supporting long sessions out), the fewest sessions first, and a
  supporting long session yields before the given count loses one more (`plan_multi.MultiLayout._search`).
  `quality_reduced` says it: "9 week(s) plan one bike quality session fewer than the 2 bike_quality gives: the
  race's own sport keeps the 1 run quality session a week quality_per_week gives, and no week layout fit 2
  quality rides beside it (one hard session a day and the hard-day spacing)"; with `quality_per_week` 0 given:
  "... no week layout fit 2 quality rides (...)". The count quoted is the one those weeks hold, not the plan's:
  where they differ (`quality_per_week` 2, two base weeks of one quality run) it is split ("keeps its run
  quality sessions (2 a week in 7 of these weeks, 1 in 2)"). The race's own given count still never changes: a week that
  cannot hold it fails with `no_week_layout` (the other 2 of the 15). Not in a triathlon or a fitness plan,
  which are unchanged. A plan that built before builds the same; no golden has two given counts.
- **A deload without a swim says so.** `volume_capped` named a normal week that swims under its
  target with no other warning; a deload was not checked, so a fitness plan's deload of 1700 m on three swim
  days, one of them blocked, planned no swim (the 1133 m left are under the shortest swim) and nothing named
  the week. A deload that plans no swim now gets the same warning ("week 4: swims 0 of 1700 m: the blocked
  date(s) 2027-12-25 take their share (567 m); the 1133 m left is under the shortest swim (1200 m), so the week
  ends below its target"), and a deload after normal weeks that planned no swim says "week 4: no swim this
  week: a deload swims a share of the normal weeks before it, and they planned no swim"
  (`plan_swim.fill_week`, in every plan with swims). A week whose swim days are all blocked says "every swim
  day of the week is blocked" (it said "the week's 0 open swim day(s) each hold a swim already"). Report only:
  no session changes, and no golden has such a deload.
- **A blocked swim day's share beside the long swim.** A blocked swim day takes its share of the week's
  metres, which the open days do not make up. That share was an even one of the whole target, though the
  week's long swim, on an open day, holds more than an even share: a 70.3 week of 4500 m on three swim days
  (Tuesday's 2000 m long swim, Thursday and Sunday) with Thursday blocked gave Thursday 1500 m, the 1000 m left
  was under the shortest swim (1200 m), and the week kept its long swim alone, the open Sunday without a swim.
  Where the long swim holds more than an even share, a blocked day's share is now of what the other swims hold,
  the target less the long swim over the other swim days: (4500 - 2000) / 2 = 1250 m, and Sunday keeps a
  1200 m swim (`plan_swim.blocked_share`), as a blocked run day's share is of the easy km. A long swim under an
  even share keeps the even share. `volume_capped` names only the blocked days that held a swim day of the
  week, not a blocked rest day beside them: "week 5: swims 3200 of 4500 m: the blocked date(s) 2027-01-07 take
  their share (1250 m); ..." (it named the blocked Monday rest day too and said 1500 m). In every plan with
  swims. The volume chain still counts a blocked day at an even share of the target (`plan_swim._close_week`),
  the metres the week would have swum there, so the weeks after grow as they did; they change only where the
  blocked week now swims more than before (the load cap's ratio and the long swim's step see it).
  No golden has a blocked swim day.
- **A given supporting count's `quality_reduced` counts the sessions placed.** The warning counted the slots
  the week layout gave, but with a small ride volume (about 2 h a week) the bike planner makes a quality ride
  too small for the week an easy ride (`quality_too_small`), so it said "one bike quality session fewer" of
  weeks holding none. It now counts the quality rides (or swims) placed: "9 week(s) plan fewer bike quality
  sessions (7 of them one fewer, 2 none of the 2 asked) than the 2 bike_quality gives: the race's own sport
  keeps one quality session a week, and no week layout fit 2 quality rides beside it (...)"
  (`plan_multi._recount_given_reduced`; it said "fit one beside 2 quality rides"). Report only.
- **A supporting sport's long session off its usual day is said.** `long_day_moved` named a default long day
  that moved only in a triathlon. In a race plan with a supporting sport the long sessions stay a day apart, so a
  half marathon's long ride sits on Tuesday or Thursday, Saturday being next to Sunday's long run, and nothing
  said so. A supporting sport's long session with no day given (the long ride's usual day Saturday, the long
  run's and the long swim's Sunday) on another day now says it: "9 week(s) have the long ride on another day
  than its usual one (sat): a race plan keeps its long sessions a day apart, and that day is next to the week's
  long run" (weeks where something else kept it off say "no week layout fit it there ..., or the day is not
  open that week"; `plan_multi._support_long_day_moved`). Not a sport whose usual day is the race's (or a
  fitness plan's lead) sport's own long day, nor a week whose usual day is not one of that sport's days. Report
  only; G17-G19 keep their long rides on Saturday and are unchanged.
- **A deload whose long ride leaves no easy ride says so.** `volume_capped`'s small leftover (the long and
  quality rides leave under one 45-minute easy ride, over a tenth of the week) spoke of normal weeks only. A
  fitness deload with one ride day, or whose other ride days each hold two sessions already, held its long ride
  only and ended under its target with no word (the long ride gives way to an easy ride only where a day can
  take one). It now says "week 4: the rides stop at 100 of 115 min: the long ride (100 min) leave 15 min, under
  one 45-minute easy ride, so the deload has no easy ride" (`plan_ride._say_small_leftover`). Report only; no
  golden has such a deload.
- **A deload's easy ride with no event duration.** A ride target is not rounded: 237 min of rides a week make
  a deload of 184.86 min, and its 140-min long ride left 44.86 min, which the plan shows as 45 but is under the
  45-minute easy ride. A deload whose leftover is under one easy ride gives way to one (the long ride shorter by
  what the easy ride needs, while it stays longer than any easy ride) only with the event's duration, which
  needs the rides' speed; rides recorded without a distance give none, so a fitness plan of run and bike held
  that long ride alone in its build deloads (140 of 185 min) while its base deload rode 135 min and an easy
  ride. Without an event duration a deload whose leftover is one easy ride at the whole minute now yields the
  same way: the long ride 135 min and a 45-minute easy ride (`plan_ride._event_long_yields`). A deload that
  still holds no easy ride says so when it ends 15 min or more under its target (under the tenth of the week
  a normal week's small leftover needs too), and one whose ride days its long
  and quality rides all take says "the long ride (140 min) and 1 quality ride (59 min) take every ride day, so
  the deload has no easy ride". In 744 synthetic fitness and bike plans the sessions change only in 21, each
  in the deloads of that shape (in one, a plan of three sports, the easy ride takes a run's day and that
  week's three easy runs become two); no golden has one. With an event duration (rides recorded with a
  distance) a deload of 184.99 min still held its 140-min long ride alone and said nothing: the 44.99 min left
  were a second under the easy ride (no easy ride) but inside the plan's 1-second slack (no yield, no
  `volume_capped`). A leftover under one easy ride by any amount now yields: the long ride 135 min and a
  45-minute easy ride, as the base deload. In 996 synthetic plans (the 744 and 252 at that edge) the sessions
  change only in 42, each in its build deloads of that shape (in two three-sport plans the easy ride takes a
  run's day).

### Plan rules v5

`RULES_VERSION = 5` in `ext/plan_engine/__init__.py` (release 1.2.2). Rules v5 are [v4](#plan-rules-v4) with the fixes
below, the plan-engine items the 1.2.0 review left open. A plan stored under v4 says `rules_changed` until it is
previewed again; accepting a weekly review's changes (`plan_preview` with `accept_changes`) is no such preview:
it patches the stored weeks, so the new version keeps the stored plan's rules version and still says
`rules_changed` (1.2.2 review: it was stamped with the server's version, which hid the note).
G1-G8 (plans of runs alone) keep their weeks: they change only in `rules_version` and
`content_hash`, and G2 in one warning's text; what changes in G9-G16 is said with each item.

- **The cap `long_short_of_race` names for a triathlon's long run.** The run's text named `long_share` "or
  your longest recent run", a cap that does not hold a triathlon's long run: it is at most max(`long_share`,
  0.55) x its week (`tri_long_share_max`), over the history floor too. It now says "a long run is at most 0.55
  of its week, and the weekly km at most ..." (G15: text only).
- **The long ride after a B race.** A long ride rule 7 limits (5-13 days before a B race, or the first
  after one) is no longer the reference of the next 20-minute step, as the run's rule 3 already had it
  (`plan_ride.step_counts`, the run's `plan_engine.step_counts`). Before, the hold before the B race set the
  step, so the long rides after the race rebuilt from it 20 minutes a week, under the long rides before it,
  and no warning said why. G16: 175 min, the hold's 120 min, the first one after the race 125 min, then 180,
  185 and 185 min (before: 140, 160 and 180); the easy rides of those weeks give the minutes.
- **A deload holds no quality session its normal weeks had none of.** In a plan of several sports, a
  sport's deload after normal weeks (since its last deload) that each asked the week layout for a hard quality
  slot and got none plans no quality session of that sport either (`MultiLayout.deload_hold`); a run's base
  weeks of strides ask for none, and a brick week's brick run counts as the run's. `quality_reduced` names those
  deloads: "2 deload week(s) plan no swim quality session: no week layout fit one in the normal weeks before
  them (one hard session a day and the hard-day spacing), and a deload holds no quality session those weeks had
  none of". Before, a 10K with swims, whose build weeks hold two quality runs and two long sessions, swam its
  only threshold swims in its deloads (one quality run fewer left the swim a hard day), so a deload held as
  many hard and long days as a build week. G15: no session changes; six deloads that already had no run or swim
  quality session say it this way. The deloads are the sport's own, and the answer shows each week by the
  race's own sport: the week of a run B race is a deload for the swims, which that race does not shape, and
  `b_race` in the answer. Such a week is said apart, as what the answer shows (1.2.2 review; the first v5 build
  counted it among the "deload week(s)"): "1 week(s) plan no swim quality session: each is a deload week of the
  swims (the plan shows it as a B race week, which the swims do not follow), no week layout fit one in the
  normal weeks before them (one hard session a day and the hard-day spacing), and a deload holds no quality
  session those weeks had none of".
- **A supporting sport's ramp is said.** A sport planned beside another sport's race (the rides of a half
  marathon with `plan_sports` `run,bike`; not a triathlon's leg) follows the rules of a race of its own, its
  peak ceiling included (rides: max(1.3 x the biggest week of 8, the start + 3 h)). When its biggest normal
  week's target is 1.25 x its start or more (`MULTI_RULES` `support_ramp_warn`) the new warning `support_ramp`,
  dated at that week, says so: "the rides grow from 278 min a week to 458 min (week 9), 1.6 x your recent weeks,
  while the runs build to their own peak: a sport planned beside the race's own follows the rules of a race of
  its own. To keep your rides as they are, leave bike out of plan_sports: the plan then works around the rides
  on your calendar". Report only: no week changes (no golden has a supporting sport). Before, a half marathon
  with rides took the rides to about 1.6 x the rider's weekly time with no word.
- **Two warning texts.** `b_race_capped` for the runs of a B race's mini-taper days names the race and
  the days it holds ("runs on the 3 mini-taper days of the bike B race on 2028-02-05 (2028-02-02 to
  2028-02-04) are held to at most 8.0 km; the km are not made up"), one warning per B race: "race-week runs
  before a B race are held to at most 8.0 km" read as every run of the week, beside a longer run four days
  before a bike B race, whose mini-taper is 3 days. A swim week without a long swim of its own says
  `volume_capped` "... (the week has no long swim of its own, so its swims stop at the last long swim before
  it, scaled to this week's metres) ..." (before: "the week has no long swim: the last one, at this week's
  share of its week, is its longest swim"; G16, two weeks, text only).
- **A week the edits emptied.** Its `volume_capped` keeps no reason of the week as built, which no session
  bears out any more: "week 1 was planned at 365 min; then your edits (overrides.applied) left the week at 0 of
  389 min" (before: "easy rides stop at 90 min, so the week ends below its target; then
  your edits (overrides.applied) left the week at 0 of 389 min"). A week an edit only shortens keeps its text
  and goes on with the final numbers, as before.
- **A run history under the easy minimum.** A runner whose last 4 weeks average under 4 km a week
  (`easy_min_km`) has no week a run fits in: every run week planned 0 km and `growth_cap` failed, so the preview
  had no commit token. A plan of several sports now starts such a runner as a new one, at 15 km a week, as it
  does one with no runs at all (`sport_new`: "under 4 km of running a week in the last 4 weeks (3.0 km): the
  runs start at 15.0 km a week"). A plan of runs is refused in plain words, as a history of no runs is ("under
  4 km of running a week in the last 4 weeks (3.0 km), so the plan has no starting volume: its shortest run is
  4 km"); `plan_assess` still answers, with that text in `missing`. A rebuilt plan keeps the start it was first
  built with.
- **A triathlon's default long day that moved is said.** `long_day_moved` spoke only for a long
  day the athlete gave. A long ride off Saturday or a long run off Sunday, the plan's own days when none is
  given, now says so too, read from the sessions as placed: "1 week(s) have the long bike session on another
  day than its usual one (sat): no week layout fit it there with one hard session a day and the hard-day
  spacing, or the day is not open that week". Before, a week 1 whose Saturday the calendar held put the long
  ride on Sunday with no word. No session changes; G13-G16 have every long ride on Saturday and long run on
  Sunday, so only two what-if variants of G15 gain the warning (`warnings_added`).
- **The easy cap's km.** A run week whose easy runs stop at the easy cap says the number:
  `volume_capped` "easy runs stop at the easy cap (10.2 km), so the week ends below its target" (G2, that text
  only; the rides' text already named its 90 min).
- **A blocked easy day keeps the week (rule 11).** In a plan of runs, a blocked date that takes only an easy
  or strides run of the week without it (or no run at all) leaves that week as it is: the week is the same
  week filled with no blocked dates, less the runs on its blocked dates (`plan_engine.fill_week` fills that
  week first, `_week_less_blocked` takes the runs off). So a blocked date that holds no run there (a rest day,
  a day the week leaves free) changes nothing, and one that holds an easy or strides run removes that run
  alone; rule 4 (80% easy) is then checked on what is left and may shorten a quality run, as in any week.
  Before, the days were laid out again without the blocked one: blocking the day of a quality slot too small
  for its session (an easy run there) put the long run on a day the week without the block leaves free
  (`test_plan_engine_edges.BlockedDateRelayout`, an expected failure until now). A blocked date that takes the
  long run or a quality session still moves it, as before. G1-G8 are unchanged.
- **A run lost to a blocked date is said (rule 11).** The new warning `blocked_run_dropped`, one for the plan,
  names each week a blocked date took an easy or strides run off, with the run's km as the same week has it
  without blocked dates, and lists the dates in `dates`: "2 week(s) lose a run to a blocked date (week 1: the
  5.2 km strides run on 2027-11-30; week 4: the 4.0 km run on 2027-12-23): a blocked date drops the run of its
  day and no other day makes up its km" ("strides run" when the week has no strides run left; up to 6 weeks
  are named, then "and 2 more week(s)"). In every plan with runs: a plan of runs, a triathlon, a race with a
  supporting sport, a fitness plan (`plan_engine.blocked_run_warning`). Report only: no session changes, and no
  golden has a blocked date on a run's day. Before, only the week's lower `planned_km` showed it, and a blocked
  strides day (which 1.2.1 moved to another day) lost the week's strides with no word.
- **Calendar sessions near a race.** Two new warnings, in every kind of plan
  (`plan_engine.calendar_race_warnings`), for long or hard sessions on the Garmin calendar that are not the
  plan's own: `calendar_in_taper` for those in the A race's taper and race weeks ("on the calendar, the long run
  on 2028-03-08 is in the taper before the race (from 4 days before it): the plan tapers its own sessions and
  keeps the calendar's as they are, so shorten or move it yourself to reach the race rested"), and
  `calendar_in_b_window` for those on a B race's mini-taper or recovery days, of a sport that race shapes ("...
  is on the recovery days after the run B race on 2028-01-23: the plan keeps its own sessions easy on those
  days (rule 7) and the calendar's as they are, so shorten or move it yourself"). Report only: no session
  changes, and no golden has such a session. Before, an 18 km calendar run on the Wednesday of race week had no
  word.
- **Calendar sessions on a rest day.** One more warning in every kind of plan, a fitness
  plan too (`plan_engine.calendar_rest_day_warnings`, added with the two above by `calendar_warnings`):
  `calendar_on_rest_day` for the calendar's own sessions, easy ones too, of a sport the plan schedules that are
  on one of the plan's rest days (`rest_days`, which every planned sport's week layout keeps free of the plan's
  own sessions): "on the calendar, the run on 2028-01-03 (mon) is on a rest day of the plan: the plan places no
  session of its own there and keeps the calendar's as it is, so it does not count on that day as rest; move it
  to another day to keep the rest day". One warning names up to 4 sessions (more: the first 3 "and 3 more
  calendar sessions") and lists every date in `dates`. A session of a sport the plan does not schedule (G14's
  club swims), one on a day that is no rest day, and one after the race or a fitness block's last day say
  nothing. Report only: no session changes, and no golden has such a session.
- **The long run and a calendar session's day.** In a plan of runs, the long run's day options (rule
  6) are tried with the days that hold no hard or long calendar session first, so it shares such a day only
  when no other day fits; and a long run that moved onto one says so: `long_moved` "the long run moved off its
  day (2027-12-05) to 2027-12-04, the day of the long ride on the calendar: no other day of the week keeps it a
  day apart from the hard and long sessions around it". Before, a runner with long calendar rides on Saturdays
  had the long run moved from Sunday onto the ride's Saturday with "the long run moved one day to keep hard
  days apart". G1-G8 are unchanged (G5's calendar week holds no long run).
- **A bike A race on three ride days or fewer plans one quality ride a week.** When
  `bike_quality` is not given and the plan has 3 ride days or fewer (`bike_days`, else `run_days`, minus
  `rest_days`; `plan_ride.FEW_RIDE_DAYS`), the default is 1 quality ride a week, not 2
  (`plan_ride.default_bike_quality`), in a bike race's plan of rides and in one with runs or swims beside it.
  Before, a gran fondo on Tuesday, Thursday and Saturday planned two quality rides and the long ride every
  normal week: no easy ride, and each week ended short of its target (`volume_capped` "every ride day holds a
  long or quality ride ..."). A count the athlete gives is kept, 2 too, with that warning as before; 4 ride
  days or more keep the default 2. The what-if variants step from the default (`bike_quality_0`,
  `bike_quality_2`). G9 (five ride days) and G10 (`bike_quality` given) are unchanged.
- **The race's own sport keeps one quality session a week.** In a race plan
  with a supporting sport (a half marathon with rides; any A-race sport with any supporting sport; not a
  triathlon, whose three sports take turns), a week that has no layout for every quality session steps the
  counts down. A count the athlete gave never did: with `bike_quality` 2 beside a run race the rides kept both
  quality rides and the race's own defaulted count went to none, so a half marathon planned no threshold or
  interval run in weeks 5 to 13. Now, before the race's own sport loses its last quality session of the week,
  a supporting sport's given count steps down too (`plan_multi.MultiLayout._search`): as few sessions as fit,
  and a supporting long session yields before the given count loses one more (`long_dropped`, as for a
  default count). The order of a week's attempts: every count as asked; the supporting sports' default counts
  down, then their long sessions out; the race's own default count down to one; then the given supporting
  counts down while the race's own sport keeps one or more; only then the race's own sport with none. The half
  marathon above plans one threshold run, one quality ride and the long run in each of those weeks, and no
  long ride there. `quality_reduced` says it with the count given: "7 week(s) plan one bike quality session
  fewer than the 2 bike_quality gives: the race's own sport keeps one quality session a week, and no week
  layout fit 2 quality rides beside it (one hard session a day and the hard-day spacing)". A count given for
  the race's own sport is kept as before (a week that cannot hold it fails with `no_week_layout`), and a week
  the race's own planner finds too small for its session says so itself (`quality_too_small`). The same
  warning's numbers are the layout's in every case: weeks that plan none of two asked are counted apart ("7
  week(s) plan fewer run quality sessions (2 of them one fewer, 5 none of the 2 asked) than the default: ...";
  it said "one run quality session fewer" of all seven). No golden has a count given for a supporting sport,
  and none has a week two short, so G1-G19 are unchanged.
- **A rebuilt week with no day left for a quality session says so.** A plan of several sports
  rebuilt late in its current week, on or after the last day of a sport that week, had no slot left for that
  sport's quality session, so none was planned, and no warning said why: `quality_said` failed and the preview
  had no commit token (a fitness plan of three sports with runs on Tuesday and Saturday, rolled on the Saturday
  of week 5; a half marathon with rides rebuilt on its last run day of the week). `long_dropped` already said
  it for the long session ("this week has no long run session: no run day of the week is left after today");
  `quality_reduced` now says "this week plans no run quality session: no run day of the week is left after
  today" (`MultiLayout.partial_out_reduced`), unless a quality session kept from the stored plan stands in the
  week. A plan of runs alone keeps its stored days up to today and was not affected.
- **No deload directly before the taper.** A deload the cadence (rule 2: after every 3
  normal weeks) would place in the week before the first taper week is skipped: that week is a normal week
  (`plan_engine.skeleton`, `NO_DELOAD_BEFORE`), in a plan of runs, rides, swims, a triathlon and any plan of
  several sports, since they share the week grid. Before, such a plan had two or three reduced weeks in a row
  before the race (a deload at 0.78, then the taper). The week grows from the normal week before it under the
  growth cap and the peak ceiling like any normal week, so 4 normal weeks in a row end at the taper. The
  invariant `deload_cadence` allows that one week more before a taper, exactly as it always did before a B
  week (3 normal weeks in a row, 4 when a B week or the taper follows), in every planner; no other invariant
  changed. A plan too short for a taper week (its taper is the race week alone: G3, a half in 5 weeks) keeps a
  deload due in the week before the race week, which is that plan's easier week before the race. A fitness
  plan has no taper and keeps its cadence (`fitness.block`: never more than 3 normal weeks in a row). G12:
  week 8 is a normal week (6000 m target, 5943 m planned in four swims with an interval set and its 1554 m
  long swim; before: a deload of 4389 m in three swims), so its `long_held` counts 7 weeks and the deload's
  `volume_capped` is gone. No other golden had a deload there.
- **A triathlon's weeks plan no very short easy runs.** Rule 4 splits a week's easy km
  evenly over every free run day, down to the 4 km easy minimum (`easy_min_km`), so a triathlon's weeks, whose
  run km sit beside the rides and swims, ran four or five runs of 4 to 5 km (G15's week 1: five of 4.1 km). In a
  triathlon's normal and deload weeks (`tri_easy_weeks`), when that split gives easy runs under 6 km
  (`tri_easy_min_km`), the week now plans the fewest easy runs of 6 km or more that hold the same km
  (`plan_engine._easy_run_count`), at least one. The runs go on days the shorter runs would have had, spread
  over them (2 of 3: the first and the last; 1 of 2: the second; `_spread_days`), the strides run's day among
  them, and the whole 100 m steps of the week's easy km are all placed (`_spread_rest`: 8.3 and 8.2 km for
  3 x 5.5 km), so the week's run km never drop: they are the same or up to 0.3 km more (less rounding). The
  long run, the quality runs, the brick run, the week's target, and every ride and swim stay as they were. A
  week keeps its shorter runs, and is not named, when no smaller number of runs fits: each run within the easy
  cap (rule 4) and no longer than the week's long run (G14's week 4: 11.7 km is over one run's 11.1 km cap, so
  two of 5.8 km stay); and when the load cap (rule 12) cuts a session, or is held, in that week or the week
  after it with the longer runs: the plan is then built again with those weeks' shorter runs
  (`plan_multi.build_combined`, at most 3 such passes, then every week's), so the longer runs cost no week km
  that the shorter ones kept (G14's week 1, whose cut is the one it had). The warning `fewer_run_days` names
  the weeks: "16 week(s) plan fewer, longer easy runs than their free run days would hold (weeks 1-12, 16, 20,
  24 and 28): split over every free run day the easy runs would be under 6 km each, so the same km are on fewer
  run days; the long run, a quality run and a brick run stay as they are" ([rules v7](#plan-rules-v7-the-fixes) adds the
  weeks of any kind whose easy runs only the 4 km easy minimum merges, G14's weeks 1 and 4 among them). Taper,
  race and B weeks and week 0 keep their split (their short runs are those weeks' own), and so does every plan
  that is not a triathlon (a plan of runs, a race with a supporting sport, a fitness plan): the 4 km minimum
  above. A blocked date still drops the run it would have had (rule 11), now a longer one when it is one of the
  fewer runs (`blocked_run_dropped` names the week and the km). Goldens: G13
  weeks 2, 3 and 5 (3 x 5.5 km to 8.3 and 8.2 km; 2 x 4.7 km to 9.5 km); G14 18 weeks (weeks 2-3, 5, 7, 9-11,
  13-15, 17-19 and 21-25: three runs of about 5 km to two of 7.4 to 7.8 km, two of 4.0 to 5.5 km to one of 8.1
  to 11.0 km; its peak week 38.3 km for 38.1); G15 16 weeks (weeks 1-12 and the deloads 16, 20, 24 and 28:
  three to five runs of 4.0 to 5.3 km to two or three of 6.5 to 8.5 km); G16 14 weeks (weeks 1-3, 5, 7, 9-11,
  13-15, 17, 18 and 20). No ride, swim, long run, quality run or brick run of G13-G16 changed, and no week's
  run km is lower.
- **A triathlon's easy run is no longer than its long run.** Beside decision 4: a small
  triathlon week with one free run day put everything the long run left on that day, so a deload ran 5.8 km
  of strides beside a 5.6 km long run and a taper week a 6.5 km easy run beside a 6.2 km one. The week's split
  now holds each easy and strides run to the week's long run (`plan_engine._cap_at_long_run`), the limit the
  fewer, longer runs of decision 4 already keep; the 100 to 300 m over it are not placed. A run as long as
  the long run stays (a week of 14.9 km on two run days: 7.4 and 7.4 km), a long run rule 7 holds keeps its own
  rule, and a plan that is no triathlon keeps its split (its easy runs may pass a short long run, rule 4).
  G13-G16 have no such week and do not change.
- **`acwr_marginal` in a swim plan.** A swim plan says `acwr_marginal`, as a run or bike plan does,
  when the gap that decides whether the load cap is enforced is within 0.02 of the 0.15 tolerance. It never did.
  Report only (G11's gap is 0.03, so it says nothing). A plan of several sports does not say it yet.

### Plan rules v4

Rules v4 (`RULES_VERSION = 4`, release 1.2.0) are [v3](#plan-rules-v3)
for a run A race at any distance from 3 km to the marathon. A marathon or half plan has the same weeks as under
v3 (G2-G5 keep their weeks, km and paces), with two exceptions: a long run that went over its time cap at the
band's slow edge is shorter (below; G1's peak long run 26.8 -> 26.2 km), and a half's marathon-pace sessions
(role `mp`) say `race pace` in their structure text and are the Garmin workout "Race pace", not "Marathon pace"
(below; G2 and G3 change only in that text). So a half plan already committed to Garmin has those workouts
replaced (their workout changes, so the next commit deletes and writes them again). Otherwise only its
`rules_version` and `content_hash` change, so a plan stored under v3 says `rules_changed` until it is
previewed again (`plan_get` shows the server's version beside the stored one: `stored.server_rules_version`,
1.2).

Session keys gain the slots `-bike`, `-swim` and `-brick` (the run of a brick) for the multisport plans
([Triathlon and plans of several sports](#triathlon-and-plans-of-several-sports); `plan_sports.SESSION_SLOTS`; `plan_store.SESSION_KEY_RE`). A run plan's keys are unchanged, the sport
is read from the key, and the stored rows need no migration. A session of another sport carries `sport` in the
answer; a run never does.

### Plan rules v3

`RULES_VERSION = 3` in `ext/plan_engine/__init__.py` (until 1.1.2). Rules v3 are [rules 1-11](#rules-1-to-11) of
[v1](#plan-rules-v1) unchanged, plus [rules 12 and 13](#rules-12-and-13). Rules v2 (1.1.0) had the same rules, except that
a ratio cut of a normal week's long run could take it below the last normal week's long run (rule 12).

What changed from v1: the answer has the `acwr` block and the `acwr_cap` invariant; plans whose recorded load
tracks Garmin can have smaller weeks (shorter quality sessions, long runs and easy runs, extra easy runs
dropped); everything else is the same, so a
plan without recorded load (`missing: training_load`) has v1's weeks.

### Plan rules v1

Plans stored with `rules_version` 1 were built by [rules 1 to 11](#rules-1-to-11) alone. The current rules,
`RULES_VERSION = 7` in `ext/plan_engine/__init__.py`, keep every one of them and add the ACWR cap ([Plan rules
v3](#plan-rules-v3)), any race distance and sport ([Plan rules v4](#plan-rules-v4)) and the review fixes of
[Plan rules v5](#plan-rules-v5), [Plan rules v6](#plan-rules-v6) and [Plan rules v7](#plan-rules-v7).

### Plan review rules v1

Releases 1.2.0 to 1.2.8. The same rules, except A8: only a red daily level triggered it, and only for a quality
session. v2 changed every `change_id`, because the id hashes the rules version: a proposal stored before the
update comes back under a new id when the week is reviewed again, and an apply token issued before the update
stops matching once the week is reviewed again (it lasts 30 minutes in any case). Review the week again for new
ids and a new token.

A proposal is made only when its value is below the plan's. Accepted changes are applied one at a time to the
stored version; each patch is checked twice and undone when it fails, with the rule: the plan rules a
shortening can break, checked week by week by the planners' own checks on the stored sessions
(`plan_engine.stored_run_problems`, `plan_ride.stored_ride_problems`, `plan_swim.stored_swim_problems`: the
long-session step `long_step`, a long run under the easy minimum `easy_min_km` or a ride or swim under the
planner's smallest `<sport>_session_min`, and 80% easy `easy_share`, a swim's 70%; a rule breaks only in a week
the stored version kept it in, whatever other weeks do), and `raises_load` when the patched version has, after
today, a week with more km, a longer long run, more quality sessions or a hard day the stored version does not
have. Two caps on one week
keep the lower one that passes: a refused lower cap leaves the other to apply.

## Golden plans

`ext/tests/fixtures/plan/` holds the plans the tests rebuild byte for byte: G1 (a spring marathon on 2028-02-25
with a half-distance triathlon on 2028-01-28 as a B race, from fictional sample numbers; signed off by hand as
the release check plan),
G2 (a 15 km a week runner), G3 (race in 5 weeks), G4 (no LT speed) and G5 (a heavy fixed TrainingPeaks
week). Since rules v2, G1 and G5 carry representative recorded loads that track Garmin (G1 models
the B race's load: the ratio cuts its mini-taper week (week 9) and the recovery week (week 10) back toward
1.3, and the race day itself stays at 1.31, held and said in a warning; G5's heavy week cuts its easy runs to
the floor and stops there), G4's
loads differ from Garmin's ratio by 0.3 (only reported), and G2 and G3 have none. Rules v4 add G6 (a 5K in 8
weeks: intervals and threshold, long runs held at the 1:30 cap near 13.7 km, a taper week at x0.80 and a race
week at x0.60 with a short interval session 4 days out), G7 (a 10K in 15 weeks with a run B race in the build)
and G8 (a custom 15 km race: the 10K's rules, its race pace by Riegel from the half prediction, no recorded
load). `test_g1_g5_weeks_unchanged_across_rules_bump` checks that G1-G5 differ from their stored versions only
in `rules_version` and `content_hash` (since the 1.2.0 app test, G1's long runs fit 3 h at their band's slow
edge, 6:51/km: the peak long run is 26.2 km, not 26.8, and the easy runs take the difference). Step B adds G9 and G10 (`ext/tests/test_plan_bike.py`, fictional riders): G9 a
160 km gran fondo in 20 weeks with an FTP of 245 W and recorded loads (5:56 at 27 km/h assumed; weeks from 6:15
to a 9:00 ceiling, long rides 3:30 to 4:00, sweet spot in base, then threshold and intervals; a taper week of
6:10 and a race week of 2:53), G10 a 100 km ride in 3:45 with no FTP (cycling heart-rate zones; 4:19 to 7:02 a
week, long rides 2:30 to 3:05, one quality ride a week, the load cap only reported). Step C adds two swim plans
(`ext/tests/test_plan_swim.py` rebuilds them): G11 (a 3.8 km swim in 16 weeks from about 8 km a week in a 25 m pool:
threshold 1:52/100 m estimated from the recent pool swims, weeks from 8.5 km to a 13.7 km peak held at the
ceiling, long swims from 3.4 km to 4.1 km (the race x 1.1), technique and threshold in base, threshold and
intervals in build and peak, the ratio enforced with no cut) and G12 (a 1.5 km swim in 10 weeks trained in a
25 yd pool with only open-water swims recorded: no threshold, so no pace target, sets in yards, about 5-6 km a
week, 1700 yd long swims, one quality swim a week, no recorded load). Step D adds three multisport plans (`ext/tests/test_plan_multi.py`,
fictional triathletes): G13 (a sprint in 16 weeks, all three sports, recorded loads: about 28 km of running,
3:45 of riding and 3.4 km of swimming a week, no long swim, one quality session per sport stepping down where the
week does not fit, bricks of 2-5 km on the Saturday long ride in build and peak, the long run on Sunday), G14 (a 70.3 with `plan_sports`
`run,bike`: no swim planned, a club's swims on the calendar planned around, weeks up to 38 km and 5:07 of
riding) and G15 (a full distance in 33 weeks, swims Monday, Wednesday, Friday and Sunday, no recorded load:
44 km, 7:40 and 6.2 km at the peak, 3:25 long rides, 2.8 km long swims, bricks up to 6 km). G13-G15 also carry
their `what_if` variants (1.2), and G16 is added: a 70.3 in 28 weeks, all three sports, Tuesday to Sunday, the
long ride Saturday and the long run Sunday, an olympic triathlon B race on Sunday 2028-04-23 and the override
`rest 2028-04-04` without a sport. The B race skips the deload before it (week 20), its week (21) holds strides
runs and easy rides and swims (no long session, no quality, nothing hard on the Saturday before or the Monday
after), the long ride and run the weekend before are held at 120 minutes and 12.8 km (rule 7), the recovery week
(22) keeps Monday to Thursday easy and has its first long ride on Saturday and long run on Sunday at their
after-race limits (125 minutes and 13.0 km); the override drops week 19's Tuesday easy run and long swim (36.7 to 32.1 km, 4400 to
2600 m; its easy ride is on Friday, where it leaves the runs their Tuesday), and week 20 still grows from week 19
as built. Its base weeks hold the long swim with Tuesday's
quality ride (`swim_share`) and, from week 6, a quality run on Thursday; the quality swim steps down there (13
weeks, `quality_reduced`).

G17-G19 are the fitness plans (1.2.2, [Fitness plan](#fitness-plan)): G17 a runner of about 13 km a week who wants
4 hours of running a week, in a 12-week block that ends short of the target (`target_beyond_block`); G18 an athlete
who runs, rides and swims and wants 8 hours a week, shared by the recent weeks' hours; G19 an athlete already at
the target, in an 8-week block that holds, with its deloads.
