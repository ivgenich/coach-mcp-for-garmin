# Deploy on Railway

Below, `<your-app>.up.railway.app` stands for your service's domain: the deploy prints it, and
with a custom domain it is the host in your `PUBLIC_URL`.

Two ways: **deploy.sh** from a clone of the repository ([Deploy with deploy.sh](#deploy-with-deploysh)),
which also builds the image from source, or, from a later release on, the **button** (a Railway
template, no terminal at all). Other platforms, as previews: [Render](deploy-render.md), [Fly.io](deploy-fly.md),
and a [VPS or Coolify](deploy-vps.md).

## Deploy with the Railway template

Not published yet: use [deploy.sh](#deploy-with-deploysh) until a later release adds the buttons.

The template will run the image each release publishes, with a volume at `/data`, the health check
`/healthz`, a generated owner secret and a `*.up.railway.app` domain. It will ask only for your time
zone.

- **Coach MCP for Garmin**
- **Coach MCP for Garmin with history and plans** (`full` mode only; adds a worker, a daily scheduler
  and Postgres with pgvector, for [History search](history-search.md) and the
  [training plans](training-plan.md))

`deploy/railway/TEMPLATES.md` is the templates' spec. The two templates are not published yet, so there is no link or
button to open: the steps below are for the day they are published.

1. Read the plan and 2FA notes in [Before you start](#before-you-start): they apply here too
   (the CLI, bash and python3 do not).
2. Press the template's button (there is none yet), sign in to Railway, and type your time zone in `REPORT_TZ`, as an IANA
   name such as `Europe/London`. Keep `GARMIN_AUTH` at `full`, or change it to `key` in the basic
   template to paste a Garmin Personal API key on the setup page later.
3. Press **Deploy**. The first deploy takes a minute or two and is done when the service shows
   **Active** (the `/healthz` check passed).
4. Read the owner secret: the service, **Variables**, `OWNER_SECRET`, the eye icon. Copy it into
   your password manager now. The setup page asks for it at sign-in, and again before it replaces
   a Garmin login or key that already works; the sign-in page asks for it each time a Claude app
   connects. Anyone who can open the Railway project can read it, and `HISTORY_TOKEN_KEY` and
   `DATABASE_URL` in the history template too.
5. Open `https://<your-app>.up.railway.app/setup` from the service's page (Settings, Networking
   shows the domain), type the owner secret, and log in to Garmin with your password and code, or
   paste your key ([The setup page](garmin-login.md#the-setup-page)).
6. The setup page's last step shows the **connector URL**, `https://<your-app>.up.railway.app/mcp`:
   add it to Claude ([Connect Claude](connect-claude.md)).

With a custom domain, set `PUBLIC_URL` ([Settings](#settings)) before you add the connector. In
the history template, Postgres stays on Railway's private network: add no TCP proxy to it.

### Updates with the template

From 1.4.2 the template leaves Railway's image auto-updates off: a patch can add a read-only tool or a
new rules version, which changes answers ([Versions](updates.md#versions)), and the
[pre-race freeze](maintenance.md#the-pre-race-freeze) covers deploy.sh only, not auto-updates.
Auto-updates would also skip the signature check in [Verify the image](deploy-docker.md#verify-the-image).
To update, after reading the [CHANGELOG](../CHANGELOG.md), change the image tag in the service's
**Settings**, **Source**. A service made from an earlier template may still have them on: turn them off
there (**Settings**, **Source**, auto updates).

The volume keeps the Garmin login and the sign-ins across updates. Railway backs up a volume
before an update only on the Pro plan; on Hobby, keep your own copy of what matters: the owner
secret in your password manager, and the Garmin login, which the setup page can redo.

## Before you start

- **Railway plan.** The trial is a one-time $5 credit for 30 days. This service uses about
  $2–4 a month, so the trial ends on **day 30**. **Upgrade to Hobby ($5/mo, includes $5 of
  usage) before then.** Otherwise the service stops, and Railway deletes trial volumes 30
  days later, which deletes your Garmin login and means redoing the [Garmin login](garmin-login.md#full-mode-the-one-time-login).
- **Verified Railway account** (the Full trial, not the Limited one; Railway asks you to
  connect GitHub). The Limited trial restricts outbound network access, which can block
  the server's calls to Garmin.
- **Turn on 2FA for Railway.** Anyone with your Railway account can read your Garmin
  session and your owner secret.
- **Railway CLI:** `brew install railway`, or `npm i -g @railway/cli` (any system with
  Node.js; on Windows, inside WSL: a CLI installed in Windows itself is not seen there). `railway ssh` also needs an SSH key
  registered with Railway. The CLI offers to register `~/.ssh/id_ed25519.pub`; if you have no
  key, run `ssh-keygen -t ed25519` first.
- **bash, git and python3.** deploy.sh is a bash script and reads the Railway CLI's JSON with
  python3. macOS and most Linux systems have all three (on macOS, `xcode-select --install`
  adds git and python3). On Windows, run it inside WSL, with the Railway CLI installed there.
- **Your time zone** as an IANA name, such as `Europe/London` or `America/New_York`
  ([list](https://en.wikipedia.org/wiki/List_of_tz_database_time_zones)). The server
  requires it (see [Settings](#settings)).
- **Your Garmin mode**, `full` or `key`: see [Garmin modes and login](garmin-login.md). The server
  requires it too. In `key` mode, create the key first
  ([Key mode: create a key](garmin-login.md#key-mode-create-a-key)): the deploy asks for it.
- Docker is **not** needed locally; Railway builds the image.

## Deploy with deploy.sh

Get the files, in a terminal:

```
git clone https://github.com/ivgenich/coach-mcp-for-garmin.git
cd coach-mcp-for-garmin
git checkout v1.4.10
```

Use the newest release tag from the repository's **Releases** page in place of `v1.4.10`.

```bash
GARMIN_AUTH=full REPORT_TZ=Area/City ./scripts/deploy.sh    # your IANA zone, e.g. REPORT_TZ=Europe/London
```

In a terminal you can also run just `./scripts/deploy.sh`: it asks for the mode and the time
zone when neither your shell nor Railway has them.

For `key` mode use `GARMIN_AUTH=key`: the script then asks for your Garmin Personal API key at a
prompt that does not show it. Later, `./scripts/deploy.sh --set-garmin-key` replaces the key. If
you have more than one Railway workspace, add `DEPLOY_WORKSPACE=<workspace ID or name>` to the
first deploy line.

`REPORT_TZ` is required: it decides what "today" and "yesterday" mean for the daily and
weekly status. The script refuses a name that is not a time zone on this machine (match
the case exactly). Later runs keep the zone already on Railway; to change it, run the
script again with a new `REPORT_TZ=...`. Without a valid `REPORT_TZ` the server does not
start, and `railway logs` shows a one-line error saying why.

On a first deploy, deploy.sh checks `GARMIN_AUTH` and `REPORT_TZ` before it creates anything:
if one is missing and it cannot ask (no terminal), it stops and nothing is created. In `key`
mode the first deploy also needs a terminal, for the key prompt. On later runs it stops before
it sets a variable or deploys anything when `GARMIN_AUTH` on Railway is not `full` or `key`, and
in `full` mode while `GARMIN_PERSONAL_API_KEY` is still set on Railway. Later runs keep the
values on Railway unless you export new ones.

The script creates the project and service, attaches a volume at `/data`, creates the
service's public domain, saves a [plan export](maintenance.md#back-up-before-a-deploy-railway)
when history search is on (before it sets any variable), generates the **owner secret**
(`OWNER_SECRET`), builds and deploys (a few minutes; it waits until Railway reports the
deployment live), and prints the **service URL** and the **connector URL**. In `full` mode, on the first deploy and in a
terminal, it then offers to run the [Garmin login](garmin-login.md#full-mode-the-one-time-login)
on the server for you.

It deploys the committed files only: `railway up` uploads a `git archive` of the checked-out
commit from a temporary folder, never your working folder, so untracked files (notes, editor or
agent folders) never reach Railway. Before it changes anything it stops when a tracked file has
changes that are not committed, since they would not be deployed: commit them, or put them aside
with `git stash push`, and run it again. It needs git and a Railway CLI that has
`railway up --path-as-root` (5.x).

### What deploy.sh deploys

A release only. It stops, before it calls Railway, unless the checked-out commit is the commit of
an annotated `vX.Y.Z` tag (every release has one; a lightweight tag made by hand does not count)
that is on `origin/main` in your clone; it prints the tag it deploys
(`Release v1.4.10 (on origin/main).`). A clone checked out at a release tag passes. If it says the
tag is not on `origin/main` here, run `git fetch --tags origin` first. To deploy a commit that is
not a release (your own change, say), add `--not-a-release`.

It records each deploy on your computer, one line each: the UTC time, the project, the service,
the commit and its release tag (or `not-a-release`). The record is `~/.local/state/coach-mcp/deploys.log`
(under `$XDG_STATE_HOME` when that is set; `DEPLOY_RECORD` sets another path), readable by you only. The
[pre-race freeze](maintenance.md#the-pre-race-freeze) compares with it.

The history worker and scheduler ([History worker](history-worker.md)) are deployed the same way,
with the same checks: `./scripts/deploy.sh --worker` and `./scripts/deploy.sh --scheduler`. With all three
services, one command deploys and checks them: `python3 scripts/deploy-all.py`
([All three with one command](history-worker.md#all-three-with-one-command)).

The project and service are named `coach-mcp-for-garmin`; for another service name, put
`DEPLOY_SERVICE=<name>` in front of every run, not only the first. In the same way the history
services are named `worker` and `scheduler` unless you put `DEPLOY_WORKER_SERVICE=<name>` in front
of `--worker` and `DEPLOY_SCHEDULER_SERVICE=<name>` in front of `--scheduler`. The script stops,
with nothing changed, on a name with a tab or another control character, one that starts with `-`
or starts or ends with a space, or one longer than 100 characters.

Before it changes anything, the script prints the Railway project and service this folder is
linked to, and it stops (nothing changed) when:

- the folder is linked to a service with another name than `DEPLOY_SERVICE` (or
  `coach-mcp-for-garmin`). If that service is your server, run again with
  `DEPLOY_SERVICE=<its name>`; otherwise link the right one with `railway service link <name>`.
- the folder has no link of its own and the Railway CLI would use a parent folder's link, which
  can name another project or service: the deploy would go there. Give this folder its own link
  with `railway link` (an existing project) and run again.
- `RAILWAY_TOKEN`, `RAILWAY_PROJECT_ID`, `RAILWAY_ENVIRONMENT_ID` or `RAILWAY_SERVICE_ID` is set
  in your shell: the CLI then ignores the folder's link. Unset it and run again.

If you already deployed from another folder (an older clone, say), run `railway link` in the
new folder and pick the same project and service before you run the script: in an unlinked
folder it creates a new project.

The owner secret is what you type on your server's sign-in page when Claude connects ([Connect Claude](connect-claude.md)): eight groups of five letters and digits, joined by dashes. The script never prints
it. Read it from Railway and save it in your password manager:

```bash
railway variable list --kv | grep ^OWNER_SECRET=
```

Later runs keep it; `./scripts/deploy.sh --rotate-secret` replaces it and signs everyone out
(see [Rotate the owner secret](maintenance.md#rotate-the-owner-secret)). If the script stops at "Public domain", create a domain in the dashboard
(the service's Settings > Networking > Generate Domain), or set `PUBLIC_URL` ([Settings](#settings)), and
run it again.

## Settings

Sign-in settings are service variables. Set one with `railway variable set NAME=value`,
except the two secrets: for `OWNER_SECRET` and `MCP_BEARER_TOKEN` use
`./scripts/deploy.sh --rotate-secret` or `--rotate-token`, or type the value at a prompt that
does not echo and pass it on stdin, never as `NAME=value` (that puts the secret in your
shell history and the process list):

    read -rs VALUE && printf '%s' "$VALUE" | railway variable set NAME --stdin; unset VALUE

Never add a variable named `GARMIN_MCP_REF` (or `GARMIN_MCP_SHA256`): Railway passes it to the
build and it would change the upstream code built, or stop the build (an empty `GARMIN_MCP_SHA256`
stops it at the Dockerfile's check). `./scripts/deploy.sh` stops before it deploys while either is
set. Don't set `EDGE_CLIENT_IP_HEADER` on Railway either: the server reads the caller's address
from `X-Real-IP`, which Railway's edge sets, and refuses any other header there, since a caller
could forge it and get past the sign-in rate limits.

| Variable | Needed | What it does |
|---|---|---|
| `GARMIN_AUTH` | yes, no default | `full` or `key`: how the server reaches Garmin ([Garmin modes and login](garmin-login.md)). Without a valid value the server does not start. |
| `REPORT_TZ` | yes, no default | Your IANA time zone, such as `Europe/London`: what "today" and "yesterday" mean for the daily and weekly status. Without a valid value the server does not start. |
| `GARMIN_PERSONAL_API_KEY` | only in `key` mode | Your Garmin Personal API key, a secret. `./scripts/deploy.sh` asks for it, and `--set-garmin-key` replaces it; without deploy.sh, use the `read -rs` line above with `NAME` = `GARMIN_PERSONAL_API_KEY`. In `full` mode leave it unset or empty, or the server does not start. |
| `OWNER_SECRET` | yes; `deploy.sh` generates it | The secret for the sign-in page: 32 to 256 characters, at least 12 different ones. A new value revokes every sign-in (not the static token). |
| `PUBLIC_URL` | only with a custom domain | This server's public https origin, e.g. `https://coach.example.com`, with no path. Unset, the server uses its Railway domain. The connector URL is this plus `/mcp`. Set it before you add the connector. |
| `MCP_BEARER_TOKEN` | no | A static token for an `Authorization: Bearer` header, for Claude Code or CI (`./scripts/deploy.sh --rotate-token` creates it). 32 to 512 characters of `A-Z a-z 0-9 . _ ~ -`, at least 7 of them different (10 from 64 characters) and not built from repeats, runs (`abc`, `123`) or common words; generate it (`openssl rand -hex 32`), never pick it by hand. claude.ai does not use it. |
| `AUTH_DB` | no | Where the sign-ins are stored. Default `/data/auth.sqlite`, on the volume. |
| `ALLOWED_REDIRECT_URIS` | no | Extra exact https redirect URIs a client may register, comma-separated, at most 10. claude.ai's and Claude Code's (`http://localhost:<port>/...`) are always allowed. |
| `ALLOWED_ORIGINS` | no | Extra browser origins allowed to call `/mcp`, comma-separated, at most 10, each `https://` (for example `https://app.example.com`; `http://` only for a loopback host when running locally). This server's own origin, `https://claude.ai` and `https://claude.com` are always allowed; requests without an `Origin` header are not checked. |
| `ORIGIN_CHECK` | no, default `on` | `off` turns the `/mcp` Origin check off. |
| `SETUP_PAGE` | no, default `on` | `off` turns the browser setup page (`https://<your-app>.up.railway.app/setup`) off. On it you log in to Garmin, or enter the Personal API key, after typing the owner secret ([The setup page](garmin-login.md#the-setup-page)). |

The optional features are off until you set their switch; see
[Optional: tracing and history search](#optional-tracing-and-history-search). A wrong value
stops the server at startup with a `launch: config error:` line, like the settings above; `RULES_V6` and
`DONE_BY_SIZE` are the exceptions (their rows say what happens).

| Variable | Needed | What it does |
|---|---|---|
| `TRACING` | no, default `off` | `on` sends traces and metrics, with no health values, to your tracing service ([Tracing](tracing.md)). |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | with `TRACING=on` | The tracing service's OTLP/HTTP https URL. |
| `OTEL_EXPORTER_OTLP_HEADERS` | usually, with `TRACING=on` | The service's auth header as `name=value`, a secret: set it with the `read -rs` line above. Caddy never sees it, and the server takes it out of its environment once read. |
| `HISTORY_SEARCH` | no, default `off` | `on` adds the history tools `find_similar_weeks` and `search_history` ([History search](history-search.md)). Needs an image built with `HISTORY=1`, a Postgres service and a worker service. |
| `CHECKIN` | no, default `off` | `on` adds the morning check-in tools `log_checkin` and `get_checkins` ([Morning check-in](tools.md#morning-check-in)). Needs an image built with `HISTORY=1` and `DATABASE_URL` (a Postgres service); pgvector, the worker and the cron service are not needed. Set it on the app service only. |
| `CHECKIN_FORM` | no, default `on` | With `CHECKIN=on`: where the Claude app shows forms, `log_checkin` asks in a confirm form before it stores or removes anything. `off` never shows it (every call takes the read-back path), for an app that says it shows forms but cannot show this one ([Morning check-in](tools.md#morning-check-in)). Set it on the app service only. |
| `RULES_V6` | no, default `shadow` | With `CHECKIN=on`: `shadow` logs one line per report date when daily rules version 6 would carry a check-in's cap over (`same` or `differs`); the advice stays version 5. `on` applies rules v6 (`rules_version` 6); `off` stops only the shadow log line ([Rules version 6](daily-status.md#rules-version-6-shadow)). A wrong value does not stop the start: it runs as `shadow` with one warning line at the first status. Set it on the app service only. |
| `DONE_BY_SIZE` | no, default `off` | `on`: an activity completes a planned workout only when it reaches half of the planned time or distance, in `get_daily_status` and `get_weekly_status` ([Done by size](daily-status.md#done-by-size)). A wrong value does not stop the start: it runs as `off` with one warning line. Set it on the app service only. |
| `SKILLS` | no, default `on` (from 1.4.2; `off` before) | Serves workflow guides for Claude as `skill://` resources, only for the tools that are on ([Skills](skills.md)); `off` turns them off. No database needed. Set it on the app service only. |
| `PLAN_TOOLS`, `PLAN_WRITES`, `PLAN_TRACKING`, `ACTIVITY_FEEDBACK` | no, default `off` | Training plans ([Turning it on](training-plan.md#turning-it-on)): `PLAN_WRITES` and `PLAN_TRACKING` need `PLAN_TOOLS=on`, and `ACTIVITY_FEEDBACK` needs `PLAN_TRACKING=on`. They need `HISTORY_SEARCH=on` and `GARMIN_AUTH=full`. Set them on the app service only: the worker does not start with them. |
| `ANALYSIS_STORE` | no, default `off` | `on` keeps `analyze_activity`'s results (numbers only) in the app's database and adds the read-only `get_metric_trend` ([Stored activity analyses](tools.md#stored-activity-analyses)). Needs an image built with `HISTORY=1` and `DATABASE_URL`. Set it on the app; with history search on, also on the worker and the cron service for the paced 6-month backfill. |
| `HISTORY` | with `HISTORY_SEARCH=on`, `CHECKIN=on` or `ANALYSIS_STORE=on` | `1` makes Railway build the image with the history packages (about 140 MB more). Railway passes service variables to the build. Set it on the app (with history search also on the worker and the cron service), before their first build. |
| `DATABASE_URL` | with `HISTORY_SEARCH=on`, `CHECKIN=on` or `ANALYSIS_STORE=on` | The Postgres URL, a secret. On Railway set it to the reference `${{Postgres.DATABASE_URL}}` in the dashboard, so the value is never typed. |
| `HISTORY_TOKEN_KEY` | with `HISTORY_SEARCH=on` in `full` mode | 32 random bytes in base64 or hex, a secret, the same on the app and the worker: the worker reads the Garmin login from Postgres with it ([History worker](history-worker.md)). |
| `ROLE` | no, default `app` | `worker` on the worker service, `enqueue` on the cron service; both need `HISTORY_SEARCH=on`. |
| `WORKER_CONCURRENCY` | no, default `1` | Job threads in one worker, 1 to 4. More threads never mean more Garmin calls: every worker shares one rate limit. |
| `HISTORY_FORGET` | no | `yes` deletes the stored history at the next start (set it on the app, the worker and the cron service), then delete the variable again ([History search](history-search.md)). |

## Health check

deploy.sh sets the service's health check path to `/healthz` on its first run. If it says it
could not, set it in the dashboard: the service's **Settings → Deploy → Healthcheck Path**,
`/healthz`. Never `/readyz`: in `full` mode it answers 503 until the Garmin login, so the first
deploy would never finish.

## Optional: tracing and history search

Both are off by default, and nothing changes until you set their variables (table above).

- **Tracing** needs only variables on this service: `TRACING=on`, the endpoint and the auth
  header of your tracing service. [Tracing](tracing.md) walks through Grafana Cloud's free tier.
- **History search** needs three more services in the same Railway project: a Postgres with the
  `vector` extension (private network only), a worker (this repository again, with `ROLE=worker`)
  and a cron service (`ROLE=enqueue`, once a day). Set `HISTORY=1` and `HISTORY_SEARCH=on` on the
  app, the worker and the cron service, and deploy them from your clone, the same commit as the app, with
  `./scripts/deploy.sh --worker` and `--scheduler` ([History worker](history-worker.md#set-it-up-on-railway)
  has the steps); [History search](history-search.md) says what is stored and how
  to delete it.

The worker and the cron service run no web server: give them no domain, no volume and no health
check path. The worker needs the same `GARMIN_AUTH` and `REPORT_TZ` as the app, and in `key` mode
the same `GARMIN_PERSONAL_API_KEY` (in `full` mode the same `HISTORY_TOKEN_KEY` instead). The cron
service never calls Garmin: it needs only `REPORT_TZ`, `HISTORY=1`, `HISTORY_SEARCH=on`,
`DATABASE_URL` and `ROLE=enqueue`, and no Garmin key.

## Next

1. `full` mode: log in to Garmin once: [Full mode: the one-time login](garmin-login.md#full-mode-the-one-time-login).
2. Add the server to Claude: [Connect Claude](connect-claude.md).
