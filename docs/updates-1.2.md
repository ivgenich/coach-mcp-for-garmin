# What was new in 1.2

The releases from 1.2.0 to 1.2.8, newest first. Later releases, versions, updating and rolling back:
[Updates and versions](updates.md).

## 1.2.8: a new README first screen

1.2.8 changes only the README's first screen: a one-line pitch, an example answer and the questions to
ask. The server is the same as 1.2.7's: update the image as usual, nothing else to do.

## 1.2.7: the same server, built a new way

1.2.7 changes only how the images are built and published, and the README's choice of host. The
server is the same as 1.2.6's: update the image as usual, nothing else to do.

## 1.2.6: 1.2.5, published

1.2.6 is 1.2.5 with a fix to how the images are published: 1.2.5's images never reached the registry,
so update from 1.2.4 straight to 1.2.6. Everything in 1.2.5 below is in 1.2.6.

## 1.2.5: pain by date, daily rules version 4, and a plan backup before each deploy

1.2.5 lets you log effort and pain for any session, your coach's too, and daily status rules
version 4 cap today's advice on that pain. `deploy.sh` deploys released versions only, guards the
days before a race, and saves your plans before each upload. The coach Project asks how every
session went and drafts a weekly note for your coach.

**New**

- **Log pain for any session.** With plan tracking on, `log_feedback` takes a `date` (yesterday or
  today) for a session that is not one of the server plan's: your coach's TrainingPeaks workout,
  another calendar workout or an unplanned one. It stores your effort and pain for that day (kept
  392 days; `clear` removes a day), and `get_weekly_status` shows the week's as
  `feedback_by_date` ([Feedback by date](training-plan.md#feedback-by-date)).
- **deploy.sh deploys releases, and guards race week.** On Railway it deploys a `vX.Y.Z` release
  tag on `main` only (`--not-a-release` deploys another commit), records each deploy on your
  computer, and in the 10 days before a race stops a deploy that changes the server unless you
  give a reason with `--freeze-override` ([The pre-race freeze](maintenance.md#the-pre-race-freeze)).
  `--worker` and `--scheduler` deploy the history services with the same checks.
- **A plan export before each deploy.** With history search on, `deploy.sh` saves your plans and
  feedback as a file on your computer before it uploads; `launch.py --import-plans` adds them back
  ([Back up before a deploy](maintenance.md#back-up-before-a-deploy-railway)).
- **A weekly note for your coach.** In the coach Project, on request: English, under 120 words,
  numbers only from the tools, your own words marked as yours, and "Drafted with Claude" at the end.
  You read it and send it; Claude sends nothing.

**Changed**

- **Daily status rules version 4 (old: 3): pain you log for a coach's session caps the advice.** With
  plan tracking on, pain of 4 or more, or sharp pain, that you log by date (`log_feedback` with
  `date`, for yesterday or today) now caps `get_daily_status`'s recommendation the way pain after a
  plan session does, with or without a plan: no hard session today while a hard or long workout is
  still on the calendar. `pain_cap` gains `source` (`plan_session` or `logged_by_date`), and its
  advice names no plan session. Flags and levels never change, and without such a record every
  answer is as before ([Rules version 4](daily-status.md#rules-version-4)).
- **After a session.** The coach Project asks once for your effort and pain after any session,
  your coach's too, stores only the numbers you give, and reads them back.
- **Today's level.** In the coach Project and the morning routine's
  summary, a value whose rule `get_daily_status` lists in `in_range` is within range: Claude does
  not call it low or change your session because of it, and on pushback restates the level once.
  Measured against the 1.2.4 text, it kept the server's verdict in 10 of 10 trials where the old
  text kept it in none ([evals report](evals-report.md#green-days-the-project-text-before-and-after-2026-12-06)).

**What to do after the update**

- Deploy before your race's freeze window. Railway with `deploy.sh`: write your race dates file
  first, check out the release (`git fetch --tags origin`, then `git checkout v1.2.5`), and deploy
  the app, then `--worker` and `--scheduler`, so the record knows each service
  ([The pre-race freeze](maintenance.md#the-pre-race-freeze)). With history search on, a server on
  1.2.4 has no plan export yet: answer yes once when `deploy.sh` asks to go on without it. The
  update only adds a table; for a copy of the database first, use the Postgres service's backups
  on Railway.
- Migration 005: with history search on, the server adds the table for feedback by date
  (`history.day_feedback`) by itself when it starts; nothing to do. Rolling back to 1.2.4
  is safe: it never reads that table, and pain logged by date then caps nothing until you update
  again. Once 1.2.5 runs, check the plan export once on Railway
  ([Back up before a deploy](maintenance.md#back-up-before-a-deploy-railway)).
- Open the connector in claude.ai and choose **Refresh tools list**, so `log_feedback`'s `date`
  and `clear` appear.
- Paste the new [instructions.md](../recipes/coach-project/instructions.md) into your coach
  Project, with your "My details" lines and the new COACH line: after any session, your coach's
  too, it asks for your effort and pain and stores only the numbers you give; on request it
  drafts a weekly note for your coach; and on a day whose checks
  find nothing it keeps to the server's level and recommendation instead of adding its own
  advice. A Project keeps the old text until you do. With the morning report routine, paste its
  new prompt too ([daily-report.md](../recipes/claude-ai-morning-report/daily-report.md)).
- Once, on claude.ai: the [privacy and memory](../recipes/coach-project/README.md#privacy-and-memory)
  settings, so your chats are not used for model training and health details stay out of
  Claude's memory.

## 1.2.4: comparing two periods, red flags, and plan rules version 7

1.2.4 adds a tool that adds up your training of two periods and compares them, so Claude quotes
the server's totals instead of doing the sums itself, and a red-flag rule for symptoms. It brings
plan rules version 7, with fixes to deloads, the load cap and easy runs. New setups name the
connector Coach MCP for Garmin.

**New**

- **Compare two periods.** `compare_periods` adds up the sessions, km, hours, average and longest
  session, heart rate, load and pace of one date range against another (default: the last 7 days
  against the 7 before), per sport and in total, with each change. A value some sessions lack is
  listed as missing, never estimated ([Tools](tools.md)).
- **Red flags, stop and refer.** When you tell Claude you have chest pain or pressure, fainting or
  near-fainting, palpitations, fever, shortness of breath at rest, or sharp or worsening pain, it
  gives no training advice for today and says one fixed sentence: see a doctor before any
  training, and call your local emergency number if it is severe or getting worse.
- **Why the daily status says what it says.** `get_daily_status` adds `in_range` (the checks that
  had all their data and raised nothing) and, with plan tracking on, `plan_context` (the plan's
  week and phase, the races ahead, the last pain you logged). Levels and recommendations are
  unchanged ([Daily status](daily-status.md)).
- **Fixes you may notice.** The sleep, HRV, training-load and VO2 max range tools say when a Garmin
  call failed instead of "No ... data found". A Garmin login error no longer ends the 15-minute
  pause after a rate limit. A `plan_cancel` just after midnight keeps the workout that became
  today's.

**What to do after the update**

- Paste the new [instructions.md](../recipes/coach-project/instructions.md) into your coach
  Project, with your "My details" lines: it carries the red-flag rule and sends sums to
  `compare_periods`. A Project keeps the old text until you do.
- Open the connector in claude.ai and choose **Refresh tools list**, so `compare_periods` appears.
- A connector you added before keeps its name; the setup page now fills in "Coach MCP for Garmin".
- Render: the Blueprint's service is now `coach-mcp-for-garmin`. A service deployed before keeps
  its name and address; if its Blueprint still syncs, turn Auto Sync off before you update
  ([Render](deploy-render.md#updates)).
- Rolling back to 1.2.3 is safe: the columns 1.2.4 adds to the sign-in and history databases are
  ignored by 1.2.3.

**What changes for plans you already have**

- Plan rules version 7 (old: 6). A plan stored by 1.2.3 says `rules_changed` until you preview it
  again. Sessions change only in these cases:
  - A base deload runs the kind of the normal base week before it (strides before any threshold),
    so a plan's first threshold run no longer falls in a reduced week.
  - No easy or strides run is longer than the week's long run when the long run can take the
    difference; the week's km stay.
  - The load cap never cuts or drops a ride or swim you eased, as it never did a run.
  - In the weekly review, accepting a ride change in a triathlon with a B race no longer shortens
    the long rides after the race.
- New or clearer warnings: `fewer_run_days` names a week whose easy km are on fewer runs than its
  free run days, now in every plan with runs (a triathlon's one warning gives each reason its
  weeks), and `easy_longer_than_long` a week whose long run could not take the difference
  ([Plan rules v7](training-plan.md#plan-rules-v7)).

## 1.2.3: a setup page in the browser, and fixes to plan warnings

1.2.3 lets the owner finish the setup in a browser: no terminal login to Garmin any more. It adds
guides for Render, Fly.io and a VPS or Coolify, and brings plan rules version 6 with the fixes that
testing the plans in the Claude app found. The project is now called Coach MCP for Garmin.

**New**

- **The setup page.** Open `https://<your-host>/setup`, type the owner secret, then log in to
  Garmin with your email, password and code (`full` mode) or paste your Personal API key (`key`
  mode). The password is used once and never stored. The page then shows the connector URL, with a
  link that opens Claude's **Add custom connector** dialog with it filled in. It also shows when a
  key expires, lists the open setup sessions and can sign them all out. `SETUP_PAGE=off` turns it
  off ([The setup page](garmin-login.md#the-setup-page)). Each of its pages ends with the server's
  version, which a bug report asks for; the log has it too, in the line `launch: starting`.
- **Key mode starts without a key.** A new `key` server starts and waits for the key on the setup
  page; until then every tool says the Garmin login is missing.
- **More places to run it,** as previews: [Render](deploy-render.md), [Fly.io](deploy-fly.md) and
  a [VPS or Coolify](deploy-vps.md). Each says "not yet tested" until it has been checked on a real
  deployment. The server reads each platform's own address and client-IP header by itself.

**What changes for plans you already have**

- Plan rules version 6 (old: 5). A plan stored by 1.2.2 says `rules_changed` until you preview it
  again. Most changes are in warnings: the plan now says what it could not keep, where before it
  said nothing. Sessions change only in these cases:
  - A blocked date on the day of the long run or a quality run moves that session as before, but
    no longer takes the week's other easy runs with it.
  - A plan that gives a quality count for the race's own sport and for a supporting sport (such as
    one quality run and two quality rides a week) no longer fails when a week cannot hold them all:
    the supporting sport steps down first, and the plan says in which weeks.
  - A blocked swim day beside the long swim keeps a swim on another open day when the week's other
    swims can hold one.
- New or clearer warnings: a blocked date that leaves the second quality run no day, a supporting
  sport's long session off its usual day, a deload with no easy ride or no swim, and a fitness plan
  whose swim target is over the 12,000 m a week a plan holds.

## 1.2.2: a fitness plan with no race, and a published Docker image

1.2.2 adds a training plan for people who have no race: you say which sports and how many hours a
week, and the plan builds toward that. It also publishes the server as a Docker image, so a Docker
setup no longer builds one, and it brings plan rules version 5 for race plans. As before, the plan
tools are off until the owner turns them on, and a plan is a preview: nothing goes to your Garmin
calendar unless Garmin writes are on and you approve each write ([Training plans](training-plan.md)).

**New**

- **A fitness plan.** `plan_assess` and `plan_preview` take `goal` `fitness`: the sports (run, bike
  and swim, any of them) and the hours a week you want to reach (1 to 14, or your own split per
  sport), in a block of 4 to 24 weeks (12 unless you say). Each sport grows from your recent weeks
  toward its share of the hours, at most the weekly growth cap, with a deload every 4th week, and
  then holds there. There is no race week and no race session. One quality session a week per
  sport at most, none at or above threshold in the first 4 weeks. It is training only: hours, km,
  minutes and metres ([Fitness plan](training-plan.md#fitness-plan)).
- **The block goes on.** A block that ends short of your target says so and how many weeks more
  it needs. Preview the plan again with its `plan_id` to plan the next block from the weeks you
  did: it keeps its week numbers. You can do that on any day of the block and for 28 days after
  its last day; later, start a new plan. In the block's last week `get_daily_status` and
  `get_weekly_status` remind you that it ends.
- **Tracking, reviews and Garmin writes** follow a fitness plan as they follow a plan of several
  sports: sessions are matched per sport, `plan_review_week` reviews the week, and with
  `PLAN_WRITES=on` the sessions of every planned sport can be written after you approve.
- **A published image.** Each release publishes the server as a container image for amd64 and
  arm64 (`ghcr.io/ivgenich/coach-mcp-for-garmin`, and one with the history packages), signed and
  with its build provenance. `scripts/setup.sh` runs that image; `SETUP_SOURCE=build` builds from
  your checkout as before ([The image](deploy-docker.md#the-image)).

**What changes for plans you already have**

- Plan rules version 5 (old: 4). A plan stored by 1.2.0 or 1.2.1 says `rules_changed` until you
  preview it again. Plans of runs alone keep their weeks. In plans of several sports and bike or
  swim plans, a plan built again can differ in these ways:
  - A bike race on three ride days or fewer plans one quality ride a week unless you give
    `bike_quality` (old: two, which left no easy ride).
  - No deload in the week before the taper: that week is a normal week (old: a deload and then
    the taper, two or three reduced weeks in a row).
  - A triathlon's base weeks run fewer, longer easy runs when the split over every run day would
    give runs under 6 km; the week's km stay.
  - In a race plan with a supporting sport, the race's own sport keeps one quality session a week:
    a supporting sport's quality count you gave steps down before the race's own sport has none.
  - Swims no longer stay at one or two swims of 1500 m for a whole plan when your weekly metres
    are between two swim counts; they grow to the next swim.
- A blocked date removes the easy or strides run of its own day and nothing else, and one warning
  (`blocked_run_dropped`) names the weeks that lose a run and its km.
- New warnings say what the plan cannot change: a long or hard session on your calendar in the
  taper, on a B race's days or on one of the plan's rest days, a supporting sport that grows to
  1.25 times your recent weeks or more (`support_ramp`), and a long session that moved off its
  usual day.
- Docker: `./scripts/setup.sh --upgrade vX.Y.Z` now starts the published image where it used to
  build one. Nothing in `.env` changes ([How to update](updates.md#how-to-update)).

**How to try it**

1. Update ([How to update](updates.md#how-to-update)), then in claude.ai open the connector and choose
   **Refresh tools list**: `plan_assess` and `plan_preview` take new arguments.
2. In a new chat, ask for example "I want to train about 6 hours a week, running and cycling.
   Build me a plan" or "Plan 3 hours of swimming a week for the next 8 weeks". You get a preview;
   nothing is written to Garmin.
3. To follow it, the owner turns on `PLAN_TRACKING` and you start the plan with Claude. When the
   block ends, ask Claude to plan the next block of the same plan.

## 1.2.0: training plans for any sport and distance

Until now the plan builder made marathon and half-marathon plans only. 1.2.0 plans any running
distance, a bike event, a swim event and a triathlon, and plans of several sports at once. Like
before, every part of it is off until the owner turns it on, and a plan is a preview: nothing goes
to your Garmin calendar unless the owner has turned Garmin writes on and you approve each write
([Training plans](training-plan.md)).

**New**

- **Any running distance.** A 5K, a 10K, a half, a marathon, or a race of your own length from 3 to
  42.195 km. Each distance has its own long-run cap (16, 20, 24 and 32 km), peak, taper and quality
  sessions: a 5K or 10K has one taper week before race week, its last quality session 2 days
  before the race and no marathon-pace runs. A race of your own length follows the rules of the
  nearest distance, and its race pace comes from Garmin's nearest prediction. An ultra is refused.
- **A bike event.** A ride of 20 to 400 km, such as a gran fondo, or its expected duration. Rides
  are planned in minutes; the long ride is capped at 4, 5 or 6 hours depending on the event. Quality
  rides (sweet spot, threshold, intervals) have % FTP targets when Garmin has your cycling FTP, else
  your watch's cycling heart-rate zones. Absolute watts are never written.
- **A swim event.** A pool or open-water swim of 0.4 to 10 km, planned in metres: long swims up to
  the race distance x 1.1 (at most 4200 m), easy, technique, threshold and interval sets, with a
  pace per 100 m (per 100 yd in a 25 yd pool) from your recent pool swims or the threshold you give.
  Pools of 25 m, 50 m and 25 yd; a 25 yd pool gets its sets and paces in yards.
- **Triathlon.** Sprint, olympic, 70.3 or full, or your own legs (swim, bike and run in km). One
  week plan for all three sports: at most two sessions and one hard session a day, and by default
  the long ride on Saturday and the long run on Sunday. Long days you give are kept while a week
  fits them, even a long run the day before your long ride. In build and peak weeks the long ride
  ends with a brick: a run of 15 to 45 minutes straight after it. A default quality session steps
  down in a week that has no room for it; a quality count you give is kept, or the plan says plainly
  that it does not fit. One load cap counts every sport.
- **Plans of several sports.** Any race can plan other sports beside its own (`plan_sports`), for
  example a half marathon with rides. The race's own sport comes first. A sport you leave out is
  not planned: its workouts on your calendar, from another app for instance, stay where they are
  and the plan works around them.
- **B races of every sport.** A run, bike, swim or triathlon (sprint, olympic, half, full) B race.
  It shapes the sports it shares hard days with: a run or bike race the runs and rides, a swim
  race the swims, a triathlon all three. A B race that shapes none of the plan's sports is not
  planned around, and the plan says so (block its date if you want the day free).
- **Edits and what-ifs in every sport.** The coach's edits (move, swap, rest, easy, shorten) work
  on rides and swims too, in minutes or metres, and an edit that would add load is still refused.
  What-if shows the goal 5% faster and slower (with a goal time; not for a triathlon yet) and one
  quality session a week fewer and one more, per sport.
- **Tracking and reviews per sport** (with plan tracking on). Each session is matched with an
  activity of its own sport: indoor and virtual rides count, pool and open-water swims too, and a
  triathlon race or a brick recorded as one Garmin multisport activity. On a day with two sessions,
  such as a swim and a run or a brick's ride and run, `get_daily_status` names both.
  `get_weekly_status` counts the sessions per sport, and `plan_review_week` reviews rides in
  minutes and swims in metres; each change it proposes names its sport.
- **Garmin writes for every sport** (only with `PLAN_WRITES=on`): rides as cycling workouts with
  % FTP targets, swims with the pool length and freestyle, and a brick's run as a running workout
  "Coach Brick run" after its ride. Only the sports the plan schedules are written, and another app's
  workout blocks a session only when it is of the same sport.
- **Docker.** `scripts/setup.sh` asks one more question: "History search and training plans?"
  (about 1 GB more RAM). Yes adds the history database, the worker and the scheduler, turns on
  history search and, in `full` mode, the plan tools, as previews only: it never turns on Garmin
  writes ([Docker](deploy-docker.md#history-search-and-training-plans)). `--check`, `--backup`,
  `--restore` and `--upgrade` cover the database too.

**What changes for plans you already have**

- Plan rules version 4 (old: 3). A plan stored by 1.1.x says `rules_changed` until you preview it
  again. A marathon or half plan built again has the same weeks as before, with two exceptions. A long
  run that went over its 3-hour cap at its pace band's slow edge is shorter (a marathon's peak long run
  26.8 -> 26.2 km). A half plan's marathon-pace sessions now say `race pace` in their structure text and
  their Garmin workout is named "Race pace", not "Marathon pace": a half plan already on Garmin has
  those workouts replaced (deleted and written again) on its next commit. The weeks, km and paces stay.
- Fixes in running plans, found by tests and the 1.2.0 review: small weeks keep their long run,
  the weekly km and long runs never shrink to nothing (a plan built on a Monday could have empty
  weeks), a 5K or 10K race week passes its easy-share check, and a cap or a blocked date never
  raises a day or a week.
- `plan_review_week` now reviews a bike or swim plan instead of answering `run_only: true`.
- Garmin writes stay behind `PLAN_WRITES`, off by default; setup.sh never turns it on. A server
  that keeps it off writes nothing to Garmin, as before.
- Docker: setup.sh never rewrites a `COMPOSE_FILE` line of your own in `.env`. When a choice needs
  another line, it stops, changes nothing and prints the line to use.

**How to try it**

1. Update ([How to update](updates.md#how-to-update)), then in claude.ai open the connector and choose
   **Refresh tools list**: `plan_assess` and `plan_preview` take new arguments.
2. On Docker without history search yet: run `./scripts/setup.sh` again and answer yes to the
   history question (`full` mode for the plan tools). On Railway the plan tools need
   `PLAN_TOOLS=on`, as in 1.1 ([Turning it on](training-plan.md#turning-it-on)).
3. In a new chat, ask for example "Assess me for a 10K on <date>", "Build a plan for a 120 km
   gran fondo on <date>", "Plan a 70.3 triathlon for <date>" or "Plan my half marathon, with my
   rides too". You get a preview; nothing is written to Garmin.
4. To follow a plan, the owner turns on `PLAN_TRACKING` and you start the plan with Claude. To get
   workouts on your watch, the owner also turns on `PLAN_WRITES`, then you reconnect the connector
   and approve each write ([How plan writes behave](training-plan.md#how-plan-writes-behave)).
