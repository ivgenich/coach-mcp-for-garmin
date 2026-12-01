# Updates and versions

## What's new

What a release means for you, the athlete and the owner of the server. Every change, with the
numbers, is in [CHANGELOG.md](../CHANGELOG.md).

### 1.2.0: training plans for any sport and distance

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

1. Update ([How to update](#how-to-update)), then in claude.ai open the connector and choose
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

## Versions

Releases follow [Semantic Versioning 2.0.0](https://semver.org/spec/v2.0.0.html) and are listed,
newest first, in [CHANGELOG.md](../CHANGELOG.md). For a version MAJOR.MINOR.PATCH:

- **PATCH** (1.0.1): fixes only. Nothing in the public API changes.
- **MINOR** (1.1.0): new things that keep the public API working, such as a new tool, a new
  optional argument, a new field in a status, or a change in the daily or weekly rules.
- **MAJOR** (2.0.0): a change that can break what you built on the public API. The CHANGELOG then
  says what to change.

The server reports its version to clients as `serverInfo.version`. Each release has a
`vX.Y.Z` tag and an entry on the repository's **Releases** page, and from 1.2.2 on two container
images tagged with that version, `X.Y.Z` ([The image](deploy-docker.md#the-image)). The Compose
files always name the exact version. The images' other tags, `X.Y` and `latest`, move with new
releases: they are there for tools that follow a line, not for this setup.

## The public API

You may rely on these; only a MAJOR release breaks them:

1. **Tool names and arguments**: the names, types and defaults of each tool's arguments.
2. **The default tool list of each mode**: removing a tool from it is MAJOR; adding one is MINOR.
3. **The JSON of `get_daily_status` and `get_weekly_status`**: every field name, the values of
   `level` and `recommendation`, the flag names, and what each means.
4. **`RULES_VERSION`**: each status carries it as `rules_version`. Any change to a rule or a
   threshold raises it, and the CHANGELOG lists the old and the new values. Removing or renaming
   a flag, a level or a recommendation is MAJOR.
5. **Settings**: the names, accepted values and meaning of the variables in `.env.example`,
   `GARMIN_AUTH` included.
6. **The connector URL** (`https://<your-host>/mcp`) and the sign-in Claude uses.
7. **What `/data` keeps**: the `full`-mode Garmin login, `key` mode's cached 24-hour access token
   and your Claude sign-ins; an update keeps them. The key itself is in your server's settings,
   which an update keeps too.
8. **The first words of the tool error texts**, the same in both modes:
   `Error: Garmin login missing or expired.`, `Error: Garmin rate limit.`,
   `Error: Garmin Connect did not answer`, `Error: Invalid input:`,
   `Error: Internal server error (ref` and `No data:`.
9. **The plan JSON** of the training-plan tools (`plan_assess`, `plan_preview`, `plan_get`,
   `plan_commit`, `plan_cancel`, `plan_activate`, `log_feedback`, `plan_review_week`,
   `plan_apply_changes`): every field name, the feasibility verdicts, the warning and
   invariant names, the session roles, the review's change kinds, and the write statuses (`done`, `partial`, `unknown`,
   `refused`, `declined`) with what each means.
10. **The plan `RULES_VERSION`**: every plan answer carries it as `rules_version`, separate from the
   status tools' one. Any change to a plan rule or number raises it, and the CHANGELOG lists the
   old and the new values; a stored plan built under an older version says so (`rules_changed`).
   Removing or renaming a verdict, a warning, an invariant or a role is MAJOR.

Not part of the public API, so any release may change them: the wording of the markdown report
text (`text_format="markdown"`), tool descriptions and server instructions; log lines; the
`sources` and debug parts of a status (`include_sources`); the plan's `window` text (the workouts
as Garmin would show them) and the names and descriptions of the workouts it writes to Garmin;
the answers of upstream's tools, which
are Garmin's own data as JSON and change when Garmin changes it; Python names inside `ext/`; the
output of the scripts.

If a new upstream version removes or renames one of its tools that this server exposes, that is a
MAJOR release here, or the upstream pin stays where it is.

## How to update

Your Garmin login or key and your Claude sign-ins stay, so you don't reconnect Claude.

- Railway with deploy.sh: in your clone, `git fetch --tags`, `git checkout vX.Y.Z` (the release
  you want), then `./scripts/deploy.sh`. With history search on, also redeploy the worker and the
  scheduler from the same checkout ([History worker](history-worker.md#stopping-redeploying-forgetting)).
- Docker: in the project folder, `./scripts/setup.sh --upgrade vX.Y.Z` (the release you want).
  It backs up the volume first, then fetches the tags, checks out the release and starts that
  release's published image (it rebuilds instead when you build from source). Your settings and
  the volume stay ([Upgrade and roll back](deploy-docker.md#upgrade-and-roll-back)). By hand it is
  the same three things: the new tag (`git checkout vX.Y.Z` changes the image version in
  `compose.yaml`), `docker compose pull`, `docker compose up -d`. The server updates its own data
  when it starts; there is no separate migration step.
- Docker, from 1.2.1 or older to 1.2.2 or newer: run the same `--upgrade` command. The server
  then runs the published image where it used to build one; nothing in `.env` changes. To keep
  building from the checkout, run `SETUP_SOURCE=build ./scripts/setup.sh` after the upgrade
  ([Build from source](deploy-docker.md#build-from-source)). The image of the old build stays on
  the disk until you remove it (`docker image prune`).

Updating a copy from before 1.0.0: set `GARMIN_AUTH=full` first
([Moving from the token-in-URL version](maintenance.md#moving-from-the-token-in-url-version)).

If the CHANGELOG says a release adds tools or changes tool descriptions, open the connector in
claude.ai and choose **Refresh tools list** ([Tools](tools.md)).

## Roll back

Roll back if a new version misbehaves: redeploy the previous deployment or image. On
Railway: dashboard → the service → **Deployments** → the last deployment from before the
change → **Redeploy**. The `/data` volume (Garmin login) is untouched.

With Docker: `./scripts/setup.sh --upgrade <previous tag>`; the upgrade printed this command
with the tag you came from. It starts the previous release's image again: an exact version stays
in the registry and is never replaced, so going back needs no build (a release before 1.2.2 is
built from the checkout, as it always was). If a release changes the sign-in database, its CHANGELOG entry says
whether rolling back is safe; if not, also put back the backup the upgrade made:
`./scripts/setup.sh --restore backups/coach-data-<date>-<time>.tar.gz`
([Backup and restore](deploy-docker.md#backup-and-restore)).

## Support

A personal project, maintained on a best-effort basis, with no SLA. Security fixes go into the
newest release only: see [SECURITY.md](../SECURITY.md).
