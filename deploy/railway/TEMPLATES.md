# Railway templates: the spec

Railway templates live in Railway's template composer, not in this repository: the owner
creates them from this spec in the Railway account that publishes them, and keeps them in step
with it. `scripts/release-check.py` reads the variable tables below (the rows whose first cell is
a variable name in backticks) and refuses a release when they set something a template must not
set (see "Rules" at the end), or when the image tags here are not the release's own version.

Guide for the person deploying: [Deploy on Railway](../../docs/deploy-railway.md#deploy-with-the-railway-template).

## Template 1: Coach MCP for Garmin

One service, `app`.

- **Source:** Docker image `ghcr.io/ivgenich/coach-mcp-for-garmin:1.4.10`. A bare `X.Y.Z` tag, which
  the person deploying moves by hand.
- **Networking:** public HTTP on, with a generated `*.up.railway.app` domain, target port 8080.
- **Healthcheck path:** `/healthz` (never `/readyz`: it stays 503 until the Garmin login).
- **Volume:** mounted at `/data`.
- **Image auto-updates:** off (from 1.4.2). A PATCH can change answers (a new rules version,
  `docs/updates.md#versions`), and the pre-race freeze, which stops changes in race week, covers
  deploy.sh only, not a template's auto-updates. Every update is a manual tag change after reading the
  CHANGELOG; Railway does not check the image signature either (`docs/updates.md`).
- **Restart policy:** on failure.
- **Not set:** `RAILWAY_RUN_UID`. The image has no `USER` line: `entrypoint.sh` starts as root,
  gives `/data` to the user `app` and then drops privileges.

Variables:

| Variable | Value | Notes |
|---|---|---|
| `GARMIN_AUTH` | `full` | Editable: `full` (Garmin password and MFA code on the setup page) or `key` (a Personal API key pasted on the setup page). |
| `REPORT_TZ` | (empty, required) | Description: "Your IANA time zone, e.g. Europe/London". |
| `OWNER_SECRET` | `${{secret(48, "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")}}` | Generated at deploy time: 48 letters and digits, about 285 bits. The alphabet is named because Railway does not document `secret()`'s default one, and the server takes only printable ASCII. |

Left out on purpose: `PUBLIC_URL` (the server takes `RAILWAY_PUBLIC_DOMAIN`), `EDGE_CLIENT_IP_HEADER`
(the server reads `X-Real-IP` on Railway), `SETUP_PAGE` (on by default) and
`GARMIN_PERSONAL_API_KEY` (a key is pasted on the setup page, never kept in a variable).

## Template 2: Coach MCP for Garmin with history and plans

Four services. Full mode only: the training-plan tools need `GARMIN_AUTH=full`, and the worker
reads the app's Garmin login from Postgres with `HISTORY_TOKEN_KEY`.

### `app`

As in template 1, from `ghcr.io/ivgenich/coach-mcp-for-garmin-history:1.4.10`, with its volume at
`/data`, public networking and the healthcheck `/healthz`.

| Variable | Value | Notes |
|---|---|---|
| `GARMIN_AUTH` | `full` | Not editable here: `PLAN_TOOLS=on` needs full mode. |
| `REPORT_TZ` | (empty, required) | Description: "Your IANA time zone, e.g. Europe/London". |
| `OWNER_SECRET` | `${{secret(48, "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")}}` | As in template 1. |
| `HISTORY_SEARCH` | `on` | |
| `PLAN_TOOLS` | `on` | The plan read tools. `PLAN_WRITES` stays off: Garmin writes are the owner's opt-in. |
| `DATABASE_URL` | `${{Postgres.DATABASE_URL}}` | A reference to the Postgres service. |
| `HISTORY_TOKEN_KEY` | `${{secret(64, "0123456789abcdef")}}` | 32 random bytes as 64 hex digits. |

### `worker`

From the same history image. No volume, no public domain, no healthcheck path (it serves no
HTTP). Restart policy on failure, never "Never": the worker exits with status 1 to be rid of a stuck
job (`docs/history-worker.md#how-the-queue-works`).

| Variable | Value | Notes |
|---|---|---|
| `ROLE` | `worker` | |
| `GARMIN_AUTH` | `${{app.GARMIN_AUTH}}` | |
| `REPORT_TZ` | `${{app.REPORT_TZ}}` | |
| `HISTORY_SEARCH` | `on` | |
| `DATABASE_URL` | `${{Postgres.DATABASE_URL}}` | |
| `HISTORY_TOKEN_KEY` | `${{app.HISTORY_TOKEN_KEY}}` | The same key as the app's. |

### `scheduler`

From the same history image, with the cron schedule `17 4 * * *` (04:17 UTC daily). No volume, no
public domain, no Garmin settings: it never calls Garmin.

| Variable | Value | Notes |
|---|---|---|
| `ROLE` | `enqueue` | |
| `REPORT_TZ` | `${{app.REPORT_TZ}}` | |
| `HISTORY_SEARCH` | `on` | |
| `DATABASE_URL` | `${{Postgres.DATABASE_URL}}` | |

### `Postgres`

Railway's PostgreSQL template with the pgvector extension, on the private network only: no TCP
proxy. It keeps its own volume.

## Publishing (the owner, in the Railway dashboard)

Nothing here can be done from the repository: the template, its id and the button belong to the
Railway account that publishes them. For each template:

1. Wait until the release named in the image tags above is published on GHCR and both images
   pull without signing in (`docker pull` of each image above, on a machine that is not logged in
   to ghcr.io).
2. Railway dashboard, your workspace, **Templates**, **New Template**.
3. **Add service**, **Docker Image**, the image above. Name the service `app`.
4. In the service's settings in the composer: **Public Networking** on (HTTP, port 8080),
   **Healthcheck Path** `/healthz`, **Restart Policy** on failure. Right-click the service,
   **Attach Volume**, mount path `/data`.
5. **Variables**: the rows of the table, exactly. Leave `REPORT_TZ` empty so the deploy page asks
   for it, and give it the description above.
6. Template 2 only: add the `worker` and `scheduler` services from the history image with their
   tables (the scheduler's **Cron Schedule** `17 4 * * *`), and a Postgres database with pgvector
   from Railway's templates. Check that the database has no TCP proxy.
7. Name the template ("Coach MCP for Garmin", or "Coach MCP for Garmin with history and plans"),
   add a short description and the repository's URL, then **Create Template**, then **Publish**.
8. Deploy it once from a clean project and run the checks in `docs/deploy-railway.md` (the
   `/healthz` answer, the setup page, the connector) and `scripts/test-edge-ip.sh`.
9. Copy each template's button URL (`https://railway.com/deploy/<code>` on the template's page,
   **Share**) and put the template buttons back: into README step 1 (deploy from the Railway
   template, no terminal; deploy.sh stays as the other way) and into the two template names in
   `docs/deploy-railway.md` ("Deploy with the Railway template", which then stops saying the
   templates are not published, and its row in `docs/README.md`; `docs/updates.md`'s "How to
   update" bullet for the template says the same). Put back the bug form's
   "Railway (template)" option (`.github/ISSUE_TEMPLATE/bug.yml`) and the README's two template
   sentences: Garmin modes (the template sets `GARMIN_AUTH` to `full`) and Updates and versions (a
   template's server updates only when you change its image tag).
10. Check that image auto-updates are off for the deployed service (service settings, **Source**,
    **Auto Updates**), whatever the composer carries.

After each release: edit both templates in the composer and move the image tags to the new
version (the release checks keep the tags in this file equal to the release's own).

## Rules (enforced by scripts/release-check.py)

A template here, in `render.yaml`, in `fly.toml` or in `deploy/coolify/compose.yaml` never sets
`MCP_BEARER_TOKEN`, `ALLOWED_REDIRECT_URIS`, `ALLOWED_ORIGINS`, `ORIGIN_CHECK`, `PLAN_WRITES`,
`GARMIN_EMAIL*`, `GARMIN_PASSWORD*`, `GARMIN_PERSONAL_API_KEY`, `SETUP_PAGE` or
`EDGE_CLIENT_IP_HEADER` (except Coolify's `X-Real-IP`), and never holds a literal `OWNER_SECRET`
or `HISTORY_TOKEN_KEY`: only the platform's generator or a reference to another service's value.
