# History worker: the job queue, the worker and the daily scheduler

History search (`HISTORY_SEARCH=on`, see [history-search.md](history-search.md)) fills its
index in the background. The work runs as jobs in a Postgres queue, done by a separate
worker service, and a small scheduler adds the day's jobs once a day. This page explains how
that works and how to set up the two extra services on Railway: you create them and set their
variables in the dashboard, then deploy them from your clone with `scripts/deploy.sh --worker`
and `--scheduler`. With Docker, `scripts/setup.sh` sets up the same services in
one step: [On Docker](#on-docker).

With history search off (the default) none of this exists: no worker, no scheduler, no
database.

## The services

| Service | Same image? | Variables that differ | Volume | Public domain |
|---|---|---|---|---|
| app (your existing MCP server) | yes | `HISTORY_SEARCH=on`, `DATABASE_URL` | `/data` (as today) | yes |
| worker | yes | `ROLE=worker` | none | none |
| scheduler (Railway cron) | yes | `ROLE=enqueue`, a cron schedule | none | none |
| Postgres (with pgvector) | Railway template | | its own | none (private network) |

All three of ours are built from the same checkout of this repository with the build argument
`HISTORY=1` (the service variable `HISTORY=1`; Railway passes service variables to the build, so
set it before a service's first build). Deploy all three from the same commit: each of them
updates the database tables when it starts.

- The **app** answers the history tools from Postgres. It never runs jobs. At startup it
  adds the catch-up jobs in the background, so a first deploy starts indexing without
  waiting for the scheduler. When the database fails, it tries again after 5 s, 15 s and 60 s, then
  every 5 minutes, until the migrations and the catch-up jobs are both done.
- The **worker** takes jobs from the queue, calls Garmin under the shared call guard
  (below), computes the embeddings and writes Postgres. It serves nothing and needs no
  port, domain or volume.
- The **scheduler** starts once a day, adds the day's jobs (the daily sweep, and a rebuild
  when the numbers history stores changed), and exits.

## Set it up on Railway

Do these in order, in the folder of your clone that `scripts/deploy.sh` deploys from.

Deploy the worker and the scheduler with `scripts/deploy.sh`, from the same checkout as the app:

```bash
./scripts/deploy.sh --worker
./scripts/deploy.sh --scheduler
```

It uploads the committed files of the checked-out commit from a temporary folder, as it does for
the app, with the same checks: a release only unless you add `--not-a-release`, the
[pre-race freeze](maintenance.md#the-pre-race-freeze) for each service on its own, and a line in
the deploy record ([What deploy.sh deploys](deploy-railway.md#what-deploysh-deploys)). It
changes no variable and no setting of these services: you set those in the dashboard (below).
The worker's upload waits until Railway reports it live; the scheduler's returns once the build
is queued (it is a cron service): watch its build in the dashboard. By default the services are
named `worker` and `scheduler`. For other names, put `DEPLOY_WORKER_SERVICE=<name>` in front of
`--worker` and `DEPLOY_SCHEDULER_SERVICE=<name>` in front of `--scheduler`, on every run:

```bash
DEPLOY_WORKER_SERVICE=coach-mcp-worker ./scripts/deploy.sh --worker
DEPLOY_SCHEDULER_SERVICE=coach-mcp-scheduler ./scripts/deploy.sh --scheduler
```

The deploy record and the pre-race freeze know each service by that name. The script stops,
with nothing changed, when the project has no service of that name, when the name has a tab or
another control character, starts with `-`, starts or ends with a space, is longer than 100
characters, or is the app's name.

### All three with one command

Once the three services exist, `python3 scripts/deploy-all.py` (from 1.4.5) deploys the checked-out commit to the
app, then the worker, then the scheduler. It runs `deploy.sh` for each, with everything deploy.sh checks, exports and
records, and passes on `--not-a-release` and `--freeze-override "reason"`. The names come from the same
`DEPLOY_..._SERVICE` variables. Between and after the deploys it also:

- waits until Railway says that each new deployment is live, the scheduler's too (up to 15 minutes each,
  `DEPLOY_WAIT_S`);
- asks the running app and worker, over `railway ssh`, for their version, and whether the database has this version's
  migrations (`ext/deploy_probe.py`);
- runs `scripts/test-connector.sh` on the app's public address.

The scheduler runs once a day and exits, so nothing can be asked there: its live deployment and the deploy record are
the check. The command reads no variable of your services, and shows the server's address as `<server>`; deploy.sh's
own output names that address, as always, but no secret.

It stops at the first failure and prints what each service runs, the command to go on, and the commands to go back to
the release before. When a new deployment crashed, it says that it is not known what runs there: the older deployment
may be gone too. In the pre-race freeze, after a run that used `--freeze-override`, the commands to go back carry an
override too, and it says so. Run it again to go on: a service is not deployed again while the deployment that this
command made there from this commit is still the newest and live. So a rollback in the dashboard is noticed, and that
service is deployed again. When all three are in place, it only runs the checks. A scheduler build that failed is taken out of the record again (a `deploy-failed`
line), so the pre-race freeze compares with what really runs.

By hand, without deploy.sh, the same upload is the command below. No check covers it: not the
release check, not the pre-race freeze, and nothing is recorded.

```bash
stage="$(mktemp -d)" && git archive HEAD | tar -x -C "$stage" \
  && railway up --ci --service worker --path-as-root "$stage"; rm -rf "$stage"
```

For the scheduler, use `--detach --service scheduler` in place of `--ci --service worker`.

1. **Postgres.** In the project: New, Database, PostgreSQL, using a template with the
   pgvector extension. Keep it on the private network (no public TCP proxy). Turn backups
   on or off as you prefer (see "Forget" under
   [Stopping, redeploying, forgetting](#stopping-redeploying-forgetting)). Railway's own backups need its Pro
   plan; [a weekly backup](maintenance.md#weekly-backup) to your computer works on every plan.
2. **App.** On the existing service, add the variables `HISTORY=1`, `HISTORY_SEARCH=on` and
   `DATABASE_URL` = `${{Postgres.DATABASE_URL}}` (a reference variable: pick it from the
   list). With `GARMIN_AUTH=full` also add `HISTORY_TOKEN_KEY` (below). Then run
   `./scripts/deploy.sh`, which builds the app again with `HISTORY=1`.
3. **Worker.** In the project: New, Empty Service, and name it `worker` (another name needs
   `DEPLOY_WORKER_SERVICE`, above). Create it in the dashboard, not with `railway add`, which
   would link your folder to the new service (then
   `railway service link coach-mcp-for-garmin` links it back). Before the first deploy, in
   Variables, use "Shared variables" or copy from the app: `GARMIN_AUTH`, `REPORT_TZ`,
   `HISTORY=1`, `HISTORY_SEARCH=on`, `DATABASE_URL` = `${{Postgres.DATABASE_URL}}`, then add
   `ROLE=worker`.
   - Key mode (`GARMIN_AUTH=key`): add `GARMIN_PERSONAL_API_KEY` too. The worker gets its
     own 24-hour access token and caches it in a temporary folder (no volume needed).
   - Full mode (`GARMIN_AUTH=full`): add the same `HISTORY_TOKEN_KEY` as the app. Do not
     add your Garmin email or password.
   - Optional: `WORKER_CONCURRENCY` (1 to 4, default 1). More threads only help the
     embedding work: Garmin calls share one bucket whatever the number of workers.
   - In Settings, Networking: no domain. No volume. Replicas: 1 is enough.
   - In Settings, Deploy, Restart Policy: "Always" (paid plans), or the default "On Failure"
     ([why](#how-the-queue-works), "A stuck job").
   - Then deploy it from your clone: `./scripts/deploy.sh --worker`.
4. **Scheduler.** New, Empty Service again, named `scheduler` (or another name with
   `DEPLOY_SCHEDULER_SERVICE`). Its variables: `REPORT_TZ`, `HISTORY=1`, `HISTORY_SEARCH=on`, `DATABASE_URL` = `${{Postgres.DATABASE_URL}}` and
   `ROLE=enqueue`. No `GARMIN_AUTH`, Garmin key or token key: it never calls Garmin. In
   Settings, Cron Schedule: for example `15 9 * * *` (09:15 UTC daily). Deploy it from your
   clone with `./scripts/deploy.sh --scheduler`, then watch its build in the dashboard.
   The time hardly matters: the worker calls Garmin only from 12:00 to 22:00 in `REPORT_TZ`,
   and the jobs say "index what is missing", not "index this hour".
5. Check the logs: the worker says `worker: on, 1 thread(s), handlers from ...`; the
   scheduler says `enqueue: N job(s) planned, M new` and exits with status 0.

### HISTORY_TOKEN_KEY (full mode only)

Railway volumes attach to one service, so the worker cannot read the app's Garmin login on
`/data/tokens`. The app therefore copies its token file into Postgres whenever it changes,
sealed with AES-256-GCM under `HISTORY_TOKEN_KEY`, and the worker opens it. The app stays
the only one that logs in and refreshes; the worker never refreshes. Make the key once:

```sh
python3 -c "import base64, secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"
```

(or `python3 -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"`, the same
thing in standard base64, or `openssl rand -hex 32`: the same 32 bytes as 64 hex digits, which is
how Railway's history template makes it) and paste the same value into the app's and the worker's
variables.
Generate it with one of these commands; do not type one. A key that is not random is refused at
startup without being shown: one made of printable characters (a phrase or password, base64
encoded), bytes that count up or down (such as 0, 1, 2 ... 31), one short block repeated, or
fewer than 16 different byte values. If the stored token is
missing or about to expire, the worker's Garmin jobs wait 15 minutes (`token_stale`, no
attempt used) until the app stores a fresh one. That happens for a few minutes before each
expiry in normal operation, so the worker logs a WARNING only once the token has been stale for
15 minutes (then at most once an hour). Each time the worker opens a new token it
loads the Garmin profile again (one call of its own through the call guard), because
garminconnect builds most addresses from the profile's display name; if Garmin's answer names
no display name, the job waits 15 minutes (`profile_missing`) and stores nothing.

With `GARMIN_AUTH=key` no token is stored: the app deletes a sealed token row an earlier
full-mode setup left in `history.garmin_token` at each start (the log then says "history search
runs in key mode: the stored Garmin token was deleted from the database").

## On Docker

On the Docker path ([Deploy with Docker](deploy-docker.md#history-search-and-training-plans))
answer yes to setup.sh's history question (or set `SETUP_HISTORY=yes`). It adds
`compose.history.yaml` to `COMPOSE_FILE` in `.env`, which brings the same four pieces as on
Railway. The app, the worker and the scheduler run the published history image (the server with
the history packages; [The image](deploy-docker.md#the-image)):

| | Railway | Docker (`compose.history.yaml`) |
|---|---|---|
| Postgres with pgvector | a template service, private network | `db`: the `pgvector/pgvector` image pinned by digest, volume `history-db`, an internal network only `app`, `worker` and `scheduler` join |
| app | `HISTORY_SEARCH=on`, `DATABASE_URL` | the same app, `HISTORY_SEARCH=on` in `.env`; Compose builds `DATABASE_URL` from `POSTGRES_PASSWORD` |
| worker | `ROLE=worker`, its own variables | `worker`, `ROLE=worker`; gets `GARMIN_AUTH`, the key or `HISTORY_TOKEN_KEY`, `REPORT_TZ` and `DATABASE_URL` from `.env` by name, never the owner secret; a small volume `worker-data` keeps the search model |
| scheduler | `ROLE=enqueue` with a cron schedule | `scheduler`: a small loop that runs `ROLE=enqueue` at start and then every 24 hours (after a failure, again in 15 minutes); on the internal network only, no Garmin setting |

`docker compose ps` shows the scheduler as `unhealthy` while its last run failed (the reason is in
`docker compose logs scheduler`) and as `healthy` again after the loop's next run that ended well (a run
you start by hand with `docker compose exec` does not change it). Nothing restarts because of it.

Docker has no cron of its own, and the image has none either. The loop needs nothing more: the
jobs say "index what is missing", so the hour does not matter, a run after a restart adds nothing
twice, and the app adds the catch-up jobs at each start anyway. Force a run with
`docker compose exec scheduler /entrypoint.sh`. On Docker the worker could read the app's volume,
but it uses the same `HISTORY_TOKEN_KEY` design as on Railway (full mode): one tested path, and
the worker never gets the Garmin login files. setup.sh makes the key and the database password,
writes them to `.env` (mode 600) and never shows them.

The checks below work the same with Docker: `docker compose logs worker` and
`docker compose logs scheduler`, and for the queue
`docker compose exec db psql -U coach -d coach -c "SELECT kind, status, count(*) FROM history.jobs GROUP BY 1, 2"`.
Updating is `./scripts/setup.sh --upgrade <tag>`: it starts all three on that release's image, after
a backup that includes the database. Turning it off is setup.sh again with no; it keeps the
database volume (delete it with `docker volume rm`, as setup.sh prints). `HISTORY_FORGET=yes` in
`.env` reaches the app, the worker and the scheduler (`docker compose up -d`); remove it again
afterwards.

## How the queue works

Jobs live in the table `history.jobs`. Each has a `kind` (`index_day`, `build_week`,
`embed_doc`, `sweep`, `rebuild`, and with `ANALYSIS_STORE=on` the [analysis kinds](#stored-activity-analyses)), a `key` (for example `index_day:2026-11-23`), a small JSON
payload with dates only, a status (`queued`, `running`, `done`, `failed`), its attempts, the
time it may run next, and a lease.

- **Claiming.** A worker takes the next ready job with
  `UPDATE ... WHERE id = (SELECT ... FOR UPDATE SKIP LOCKED LIMIT 1)`: two workers never get
  the same job, and neither waits for the other.
- **Leases.** A claim holds the job for 5 minutes and the worker renews it every minute. If
  a worker dies (a crash, a redeploy), its lease runs out and any worker's reaper (every
  minute) puts the job back in the queue. Each claim has its own token, so a late write
  from the dead worker changes nothing.
- **A stuck job.** The renewals stop once a job has run for 2 hours, more than twice what the slowest healthy
  job can take (a job takes seconds; the backfill is a chain of short jobs, not one long one). The worker logs
  one line, `worker: stuck for 120 min (index_day job): ...`, lets its other threads finish the job they run, and
  exits with status 1, because a hung thread cannot be ended any other way. Docker (`restart: unless-stopped`)
  and Railway (restart policy "On Failure" or "Always") then start it again, the lease runs out, and the job goes
  back to the queue behind the jobs already waiting, with one attempt used: one that hangs every time is `failed`
  after 6 attempts, as below. Railway's default is "On Failure" with at most 10 restarts: set the worker's
  policy to "Always" (paid plans) or raise that number, so that no run of restarts leaves it stopped, and
  never to "Never".
- **No double work.** A key can have only one unfinished job, so adding a job twice adds
  no second job: the waiting job's payload takes in the new one (new keys win, and a flag
  such as `recheck` or `backfill` that was true stays true). Adding a job whose key is running
  merges its payload the same way and runs that job once more after it finishes, at most 3
  times in a row (so a job that adds its own key cannot run for ever); after that the add
  changes nothing and the job ends. Every write is an upsert keyed by account, date and kind,
  so running a job again writes the same rows.
- **All or nothing.** A job's own rows, the follow-up jobs it adds (for example
  `index_day` adds `embed_doc` and, when the week is complete, `build_week`) and its "done"
  are one Postgres transaction (the outbox pattern). A crash in between leaves nothing
  half-done.
- **Retries.** A failed job waits 1 min, 5 min, 30 min, 2 h, then 6 h (each +-20% so retries
  spread out), and after 6 attempts it is `failed`: the dead-letter state, kept 30 days.
  Bad input and "no data" are not retried. Done jobs are deleted after 7 days.
- **Retention.** The daily sweep deletes the days, weeks, their vectors (and any vector dated before the
  retention's first day, so a sweep stopped half way leaves none for good), plans, check-ins and analyses past
  their retention first, also while `history.meta` records another Garmin account (it then queues nothing else).
- **Deploys.** The `analysis_sweep` and `rebuild` jobs carry the versions of the build that queued them. A
  worker of an older build puts such a job back for a minute (`newer_build`), so during a deploy the old worker
  never runs the new app's job with its old rules; after 2 hours (a worker left on an older release) the job
  ends without running, with one WARNING that says to give the worker the app's release and switches (the
  `switch_off` sweep above ends the same way).
- **Garmin limits are not failures.** A Garmin rate limit or login error pauses every worker
  (6 h or 24 h, below), and the job waits for that without using an attempt. So does a job
  the call guard holds back (quiet hours, a live call running, the bucket empty). A job waits for a
  cooldown an hour at a time: when it ends early (you signed in to Garmin again), the jobs run within the hour.

## Stored activity analyses

With `ANALYSIS_STORE=on` on the worker and the scheduler (from 1.4.0; [Tools](tools.md#stored-activity-analyses)),
the scheduler adds a daily `analysis_sweep` and the worker runs four more kinds (`ext/analysis_jobs.py`). The app
with the switch on queues the sweep at its start too; a worker without the switch completes these jobs and does
nothing (no Garmin call, a log line), so none stays queued. The sweep it first puts back, every 10 minutes for up
to 2 hours (`switch_off`): when you turn the switch on, the app often restarts before the worker, and the worker
that gets the switch a little later still finds the day's sweep. `compose.history.yaml` passes
`ANALYSIS_STORE` from `.env` to the worker and the scheduler.

- `analysis_sweep` (no Garmin call): deletes rows past the retention, queues `analysis_rederive` when a row has
  another rules or metrics version (1.4.1 raises the metrics version to 3, so its first sweep re-derives every
  stored row), the scan of the last 14 days, the next older scan until the backfill has gone 6
  months back (`history.meta` key `analysis_scanned_from`), and once the backfill has passed it, one older
  window listed again, a different one each day (13 in turn), so an activity whose analysis failed for good
  (Garmin down for hours) is tried again within about two weeks.
- `analysis_scan`: one Garmin call per 100 activities (up to 5), the activity list of 14 days; an `analysis_one` for each run, ride or swim not
  stored under the current rules. A list that failed moves nothing: the next sweep tries the same window again.
- `analysis_one`: one activity analysed through the guarded client and stored in the job's transaction. An
  activity already stored is never fetched again. It makes only the calls the stored extract needs: the
  activity, its laps and, for a ride, the FTP; in `key` mode the activity and its FIT file. A call the guard
  holds back pauses the worker like an `index_day` call, without using an attempt, and nothing is stored short
  of it. An activity Garmin does not have, or one with no laps to store, fails at once (no retry), and the
  scans under the same rules version skip it from then on (`history.meta` key `analysis_nothing`: the newest
  such activities, as many as fit); a Garmin failure is retried as usual, and so is a laps call that did not
  answer within the analysis's 30 s (Garmin may have the laps), or, in `key` mode, a FIT file that took longer
  than 20 s to read (a busy machine, not a bad file). In `key` mode, when two other jobs are reading FIT files, it waits up to 25 s for
  one to finish, then goes back to the queue for a minute without using an attempt (`fit_busy`). The worker's client has no calendar read, so an analysis stored
  by the worker has no planned-workout targets (`interval_compliance` lists it as `no_targets`) and no feedback;
  `analyze_activity` called from Claude stores the same activity again with them. Its laps of a one-step workout
  have no step, and count as one steady block for `ef` all the same.
- `analysis_rederive`: 200 rows at a time re-derived from their stored extract, no Garmin call. Of an activity stored
  under several older rules versions, the latest one is kept. It takes no Garmin
  call and none of the daily share, so a new metrics version re-derives a six-month store within the day. When
  the activity already has a row under the new rules version (`analyze_activity` stored it again with its
  targets), that row stays and the old one is only deleted.

Pacing and the shared budget: every call goes through the guard below (5 s apart, 300 a day, 12:00 to 22:00,
the pause after a rate limit). The scan and analysis jobs are queued at priority -10, so a queued `index_day` job
is always taken first, and they use at most 150 of the 300 daily calls (`history.meta` key `analysis_calls`): a
job reserves its calls before it starts, in one step with the check (under a lock on that row, so two workers
never pass the share together), and gives back what it did not use. Past
that share a job waits for the next window without using an attempt. Job keys are the window's last day
and the activity id, so a crash, a restart or a second sweep resumes where it stopped and adds nothing twice.

## The shared Garmin call guard

All Garmin calls, from the app's tools and from every worker, go through one guard whose
state is one row in Postgres (`history.guard_state`):

- a rate limit seen anywhere pauses the workers 6 hours (a login error: 24 hours) and live
  tool calls 15 minutes; the two have a column each, so one never ends or shortens the other
  (an older row's one cooldown still counts, and the app adds the columns at startup);
- live calls first: a worker makes no call while a tool call ran in the last minute;
- one bucket for all workers: at most one call every 5 seconds and 300 a day;
- workers call Garmin only from 12:00 to 22:00 local time (`REPORT_TZ`).

The row also keeps when a Garmin call last worked and when one last failed, with the fixed reason
(`login`, `rate_limited`, `unavailable` or `guard_pause`), from the app and every worker, for the
setup page and `launch.py --garmin-status`
([Is Garmin still working?](garmin-login.md#is-garmin-still-working)). A success is written at most
once a minute.

The app never waits on Postgres for this: it keeps its own copy and writes in the
background. A worker that cannot reach Postgres makes no Garmin call at all.

## Watching it

With tracing on ([tracing.md](tracing.md)) the worker sends:

- one span per job (`history.job`, with the kind, the attempt and how long it waited in the
  queue), joined to the scheduler's trace;
- `coach.jobs` (finished jobs by kind and status), `coach.queue.wait`,
  `coach.queue.depth` (jobs by status), `coach.queue.oldest_age` and `coach.garmin.cooldown.active`. The dashboard alerts on
  any failed job and on a ready job older than a day.

Without tracing, the worker's log says what it does (job ids, kinds and fixed error groups;
never Garmin data, names or tokens). The Garmin client library's own log lines (a failed call
quotes the address, which holds your display name, and Garmin's answer) are replaced by one
fixed line each, `garmin library: one ERROR line of garminconnect was hidden ...`, in the
worker, the scheduler and the app alike; any value registered as a secret reads `<redacted>`. To look at the queue directly, open the Postgres
service's Data tab (or `psql` from a Railway shell) and run:

```sql
SELECT kind, status, count(*), min(next_run_at) FROM history.jobs GROUP BY 1, 2 ORDER BY 1, 2;
SELECT key, attempts, last_error_group, finished_at FROM history.jobs WHERE status = 'failed';
```

`last_error_group` is a fixed name: `rate_limited`, `login`, `unavailable`, `no_data`,
`bad_input`, `internal`, `lease_expired`, `token_stale`, `profile_missing`, `quiet_window`, `live_busy`,
`bucket`, `cooldown`, `daily_cap`, `guard_unavailable` or a handler's own (for example
`account_mismatch`, `prepare_stale` when a day or a week changed while its Garmin data was fetched, `fit_busy` when
every FIT slot stayed taken, `newer_build` or `switch_off` for a job put back during a deploy).

To run a failed job again after fixing the cause, delete its row; the next sweep adds it
again:

```sql
DELETE FROM history.jobs WHERE status = 'failed' AND key = 'index_day:2026-11-23';
```

## Stopping, redeploying, forgetting

- **Redeploy or restart.** The worker finishes its running job on SIGTERM when it can; if
  the platform kills it first, the lease runs out and another run picks the job up.
  Nothing is lost. Railway sends SIGKILL right after SIGTERM unless the service sets a
  draining time: give the worker one, for example the service variable
  `RAILWAY_DEPLOYMENT_DRAINING_SECONDS=30` (a day's Garmin calls take a few seconds). The app
  needs none: it holds no state, and Caddy (PID 1) stops at once, which ends the server with
  it.
- **Update.** Deploy the same commit to all three: in your clone, `python3 scripts/deploy-all.py`
  ([All three with one command](#all-three-with-one-command)).
- **Pause indexing.** Remove the worker service, or set its replicas to 0. Jobs wait in the
  queue.
- **Forget.** Set `HISTORY_FORGET=yes` on the app, the worker and the scheduler (see
  [history-search.md](history-search.md#forgetting)). The app deletes the schema `history`, which holds
  the stored history and also the job queue, the guard's row and the stored Garmin token.
  While the flag is set the worker stays idle and the scheduler adds nothing, so neither
  recreates the tables. Remove the flag from all three afterwards.
- **Turn it off.** Delete the worker and scheduler services, set `HISTORY_SEARCH=off` on the
  app (or remove it), and delete the Postgres service if you no longer want the data.
  In full mode the app deletes the sealed Garmin token row (`history.garmin_token`) at its next
  start, as long as `DATABASE_URL` is still set on it; the log then says "history search is off:
  the stored Garmin token was deleted from the database". An image built without `HISTORY=1`
  has no database driver and cannot check: it logs one line saying the stored token could not be
  checked or deleted (build once with `HISTORY=1`, or drop the table `history.garmin_token` by
  hand). Postgres backups taken before keep
  their copy of that row for as long as your backup settings keep them (check your Railway
  backup settings). Remove `HISTORY_TOKEN_KEY` from the worker service too (and from the app).

## Cost

Estimates on Railway's usage pricing: the worker is small and mostly idle, about $1-3 a
month; the scheduler runs for a few seconds a day, near $0; the Postgres about $3-5. In all,
about $4-8 a month on top of the app. On Docker there is no fee: plan for about 1 GB more
memory on the machine (Postgres, the worker and its search model).
