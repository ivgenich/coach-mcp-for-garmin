# Troubleshooting

Logs: on Railway, `railway logs` or the service's logs in the dashboard; with Docker,
`docker compose logs app` in the project folder (`docker compose logs tunnel` for the tunnel,
`docker compose logs edge` for Caddy with a domain on the server).
Below, "the server log" means these.

Never paste the output of `docker compose config`, `docker inspect`, `railway variable list --kv`
or `railway environment config --json` into an issue or a chat: they show your secrets.

| Symptom | Cause | Fix |
|---|---|---|
| `401` | Not signed in, or the sign-in expired or was revoked (for example after a new owner secret); or a wrong static token | claude.ai: Customize → Connectors → your connector (Coach MCP for Garmin, or the name you gave it) → **Reconnect** (or the **Connect** card in a chat), then type the owner secret. Claude Code: `/mcp`, sign in again. Static token: the header must be `Authorization: Bearer <token>` |
| `410` | The removed `https://<your-app>.up.railway.app/<token>/mcp` form | Use `https://<your-app>.up.railway.app/mcp` and sign in ([Connect Claude](connect-claude.md)); see [Moving from the token-in-URL version](maintenance.md#moving-from-the-token-in-url-version) |
| `403` with `Origin not allowed` | A browser-based client sent an `Origin` header this server does not allow | Add that origin to `ALLOWED_ORIGINS` (comma-separated), or set `ORIGIN_CHECK=off` |
| The setup page (`/setup`) answers `404` | `SETUP_PAGE=off` is set, or the server runs on stdio | Delete `SETUP_PAGE` (or set it to `on`) and deploy the change; or log in from a terminal ([Garmin modes and login](garmin-login.md)) |
| The setup page says **A setup form posted from another site, or from an old copy of this page, is refused** | The form came from a page that was open before you signed in again, or the browser sent it from another address than the server's own (`PUBLIC_URL`) | Open `https://<your-host>/setup` again and repeat the step. If it happens every time, check that the address bar shows exactly the host in `PUBLIC_URL` |
| The setup page says **This looks like the owner secret, not your Garmin password** | Your password manager filled the owner secret into the Garmin password field | Type or paste your Garmin password. Nothing was sent to Garmin |
| The setup page says **Garmin is limiting logins for this account** | Garmin answered a login with its rate limit. The page closes its Garmin login for an hour (a day after a second time) | Wait until the time it shows. Do not try from a terminal meanwhile: more tries make Garmin's limit longer |
| The setup page says **Too many Garmin login tries from this page** | The server allows 3 Garmin logins in 15 minutes and 6 in 24 hours, to protect your Garmin account | Wait until the time it shows, then check the email and password before you try again |
| The setup page says **A Garmin login is already running** | Garmin took longer than two minutes to answer | Reload the page in a minute; it shows the code form or the result. Do not send the form again |
| `429` from the sign-in | Too many sign-in requests from one address | Wait the seconds in `Retry-After` (at most an hour), then start again from claude.ai |
| claude.ai cannot finish adding the connector | The URL differs from the one the server names: a trailing slash, `http://`, or a custom domain without `PUBLIC_URL`; or the deployment is not up | Use the connector URL exactly as your deploy printed it, and run `test-connector.sh` with the same origin. For a custom domain, set `PUBLIC_URL` ([Settings](deploy-railway.md#settings)), then remove the connector and add it again |
| The sign-in page says the link expired or was already used | It works once, for 10 minutes; three wrong secrets cancel it | Start again from claude.ai (or `/mcp` in Claude Code) |
| claude.ai cannot reach a Docker server (it cannot add the connector, or every call fails) | The tunnel is down; the route's service URL is not `http://app:8080`; or `PUBLIC_URL` in `.env` is not `https://` plus the tunnel's hostname | `docker compose ps`: `app` must be healthy and `tunnel` running. `docker compose logs tunnel` shows whether the tunnel connected. Check the route in Cloudflare (**Networking → Tunnels**, your tunnel, **Routes**) and `PUBLIC_URL`; after a change in `.env`, run `docker compose up -d --force-recreate app` |
| Claude gets `403` or `429` from a Docker server, and the server log shows no such request | A Cloudflare feature blocks Claude: Bot Fight Mode, the AI agent policy set to Block, Under Attack mode, a WAF, rate-limiting or cache rule, or an Access application | Turn it off for this hostname, as [Cloudflare settings that block Claude](deploy-docker.md#cloudflare-settings-that-block-claude) says |
| `curl https://<your-host>/healthz` or `test-connector.sh` gets a Cloudflare page (`Just a moment...`, a challenge, or a redirect to `<team>.cloudflareaccess.com`), not `200` | Bot Fight Mode or Under Attack mode challenges the call, or a Cloudflare Access application guards the host name. Claude cannot pass either | Turn off Bot Fight Mode and Under Attack mode, and delete the Access application for this host name ([Cloudflare settings that block Claude](deploy-docker.md#cloudflare-settings-that-block-claude)); then `./scripts/setup.sh --check` |
| `scripts/setup.sh` says Docker Compose is too old, or that only `docker-compose` (Compose v1) is installed; or `docker compose` answers `'compose' is not a docker command` | This setup needs the Compose plugin, version 2.20 or newer (`docker compose`, with a space). The old `docker-compose` v1 is not supported | Update Docker Desktop, or on Linux install the `docker-compose-plugin` package from Docker's own repository ([Docker](https://docs.docker.com/compose/install/linux/)). `docker compose version` must show 2.20 or newer |
| A Docker server with its own domain (HTTPS choice 2) gets no certificate: `docker compose logs edge` shows `could not get certificate from issuer`, `challenge failed` or `will retry`, and `setup.sh --check` says the certificate could not be obtained | The domain's DNS record does not point at this machine (yet); port 80 or 443 is closed (the machine's firewall, the cloud's firewall or security group, the router's port forward); or Let's Encrypt's rate limit for failed checks or repeated certificates | Fix the DNS record (check it with `dig +short <your-host>` from another network) and open both ports, then wait: Caddy retries by itself, and `docker compose restart edge` makes it try at once. After a rate limit, wait the time the log names. Never delete the `edge-certs` volume: it holds the certificate ([Troubleshooting a domain on this server](deploy-docker.md#troubleshooting-a-domain-on-this-server)) |
| `docker compose up` stops with `address already in use` for port 80 or 443 (HTTPS choice 2) | Another web server on this machine uses the port | `sudo ss -ltnp` shows which program; stop it or move it, then `docker compose up -d` |
| The Docker server starts, but claude.ai cannot finish adding it, or the sign-in page names another address | The host name differs between the tunnel's route in Cloudflare, `PUBLIC_URL` in `.env` and the connector URL; they must be the same, with `https://` | Fix the route or `PUBLIC_URL` (`./scripts/setup.sh` asks again if you answer no to keeping `.env`), run `docker compose up -d --force-recreate app`, then remove the connector in claude.ai and add it again with `https://<your-host>/mcp`. `./scripts/setup.sh --check` runs `test-connector.sh` against `PUBLIC_URL` |
| `/readyz` 503 | `full` mode: the Garmin login is not done or still loading, or Garmin refused it (with `"garmin_login":"retrying"`: Garmin did not answer, and the server tries again by itself). `key` mode: Garmin refused the key when the server started | `full`: do the [Garmin login](garmin-login.md#full-mode-the-one-time-login) and wait 30 s. `key`: [Renew the Garmin key](maintenance.md#renew-the-garmin-key-key-mode). Check the server log |
| `scripts/setup.sh` stops: `The database volume ..._history-db exists, but .env has no POSTGRES_PASSWORD for it` | History search was on before, and this `.env` is a new one (or the line was deleted). The database keeps the password it was made with, so a new one could never open it | Put back the `.env` you kept, with its `POSTGRES_PASSWORD` line, and run setup.sh again. To start the history from nothing instead: `docker volume rm <project>_history-db` (the stored history is lost; the worker fills it again) |
| Docker with history search: `app` does not start, or `worker` or `scheduler` keeps restarting; `docker compose logs` shows `launch: config error:` lines about `HISTORY_SEARCH`, `DATABASE_URL`, `HISTORY_TOKEN_KEY`, `PLAN_TOOLS`, `PLAN_TRACKING`, `ACTIVITY_FEEDBACK`, `CHECKIN`, `ANALYSIS_STORE` or `SKILLS` | `.env` and `COMPOSE_FILE` do not agree: `HISTORY_SEARCH=on`, `CHECKIN=on` or `ANALYSIS_STORE=on` without `compose.history.yaml` in `COMPOSE_FILE` (the image has no history packages and there is no database), `HISTORY_TOKEN_KEY` missing in `full` mode, `PLAN_TOOLS=on` in `key` mode, `PLAN_TRACKING=on` without `PLAN_TOOLS=on`, `ACTIVITY_FEEDBACK=on` without `PLAN_TRACKING=on`, or a switch that is not `on` or `off` | Run `./scripts/setup.sh` and answer the history question: it writes the lines that fit your Garmin mode. `./scripts/setup.sh --check` names the line that is wrong ([History search and training plans](deploy-docker.md#history-search-and-training-plans)) |
| Docker with history search: `docker compose up` waits, then says `dependency failed to start: container ...-db-1 is unhealthy` | Postgres could not start: not enough memory or disk, or the `history-db` volume was made by another Postgres version | `docker compose logs db` names the cause. Free memory (history search needs about 1 GB more) or disk, then `docker compose up -d` |
| The deployment keeps failing at startup; the server log shows `launch: config error:` lines | A setting the server checks: `GARMIN_AUTH` missing or not `full` or `key` (the line starts `launch: config error: GARMIN_AUTH`), `GARMIN_PERSONAL_API_KEY` missing or malformed in `key` mode or not empty in `full` mode, `REPORT_TZ` missing or not a valid IANA zone, `GARMIN_ENABLED_TOOLS` naming a tool that is not in `config/enabled-tools.txt` (in `key` mode, `config/enabled-tools-key.txt`), `GARMIN_DISABLED_TOOLS`, `GARMIN_TOOL_PROFILE` or `GARMIN_MCP_HTTP_TOKEN` set, or a sign-in setting (`OWNER_SECRET` missing, too short or too simple; `PUBLIC_URL` not an https origin; `MCP_BEARER_TOKEN` malformed, with too few different characters (7, or 10 from 64 characters) or built from repeats, runs or common words, `AUTH_DB` or `ALLOWED_REDIRECT_URIS` malformed) | Fix the variable each line names ([Settings](deploy-railway.md#settings), [Tools](tools.md)); Railway redeploys by itself; with Docker, run `docker compose up -d --force-recreate app` after you fix `.env`. `./scripts/deploy.sh` generates a missing `OWNER_SECRET`. For `AUTH_DB: cannot open ...`, deleting the file signs everyone out and starts fresh |
| The deployment keeps failing at startup; the log shows `launch: config error: EDGE_CLIENT_IP_HEADER=... cannot be trusted on ...` or `... is only for Fly.io` | `EDGE_CLIENT_IP_HEADER` names a header this platform's edge does not overwrite, so a caller could forge it and get past the sign-in rate limits | Delete the variable: on Railway, Render and Fly.io the server picks the platform's own header. With Docker, keep the value `compose.yaml` sets |
| The deployment keeps failing at startup; the log shows `launch: config error: the environment holds the variables of more than one platform` | Variables copied from another platform (for example `RAILWAY_...` set by hand on Render), so the server cannot tell which address and which client-IP header are its own | Delete the variables that belong to the other platform |
| Everyone gets `429` from the sign-in or the setup page at once, on a server behind Cloudflare's proxy or another CDN | Every caller reaches the server from the CDN's few addresses and shares one rate limit | Turn the CDN's proxy off for the host name (DNS only), or see [A CDN in front](deploy-vps.md#a-cdn-in-front) |
| The deployment keeps failing at startup; the server log shows `entrypoint: FATAL: PORT must ...` | `PORT` is not a whole number from 1 to 65535, or it is `8000`, the internal port Caddy forwards to | Delete the `PORT` variable you set on Railway (Railway sets `PORT` itself); with Docker, keep `PORT: "8080"` in `compose.yaml` |
| Tool call fails right after a deploy | The only container is being replaced | Wait about a minute and retry |
| Garmin login keeps failing (`full` mode) | Garmin rate limit or lockout | Wait 1–24 h; check you can log in at connect.garmin.com |
| `server/discover` answers `400 Unsupported protocol version` | The running image is still on mcp 1.x (an old deployment, or a rollback) | Deploy the current repo; `scripts/test-protocol.py` should then pass its `modern` check |
| `400` with `"header does not match"` (code -32020) | A 2026-07-28 client sent `Mcp-Method` / `Mcp-Name` / `MCP-Protocol-Version` headers that disagree with the request body. Caddy forwards these headers unchanged | Client-side bug; retry with another client, or check a proxy in between is not rewriting headers |
| `413 Request body too large` | mcp 2.x rejects request bodies over 4 MB | No tool here needs that; check the client |
| A tool answers `Error: Garmin login missing or expired. ...` (`/readyz` still answers 200, with `"garmin_login":"expired"` in its body) | `full` mode: the Garmin login on the server is missing, or its tokens expired | Redo the [Garmin login](garmin-login.md#full-mode-the-one-time-login); see [Maintenance](maintenance.md#garmin-login-expired-full-mode) |
| Local install: a tool answers `Error: Garmin login missing or expired. ...` | `full` mode: you have not logged in on this computer, or the login expired. `key` mode: the key is wrong, deleted or expired | `full`: run the `coach-garmin-login` line of [Local install](local-install.md#1-log-in-to-garmin-once-full-mode) again, then restart Claude. `key`: make a new key and put it in the extension's settings (Claude Desktop) or in the `claude mcp add` line (Claude Code) |
| Local install: Claude Desktop shows the extension as failed, or Claude Code lists no Garmin tools | `uv` is not installed or not found; the Garmin mode is not `full` or `key`; the time zone is not an IANA name; or a switch needs `LOCAL_DB` | Install uv, check the settings, and read the server's log in Claude: a setting it refuses is a line that starts with `launch: config error:` ([Local install](local-install.md)) |
| In `key` mode, `/readyz` says ready but tools say the Garmin login is missing or expired | `/readyz` 200 means Garmin did not refuse the key when the server started, or the server reused a saved access token. The key was deleted or has expired since; the body then says `"garmin_login":"expired"` | Create a new key and put it in place: [Renew the Garmin key](maintenance.md#renew-the-garmin-key-key-mode) |
| A tool answers `Error: Garmin rate limit. ...` | Garmin refuses calls from the server for a while (too many calls or logins in a short time). For 15 minutes after that, the server's call guard answers the same text without calling Garmin, so retries cannot extend the block; the server log then shows `Garmin call refused by the call guard: rate_limited`. A daily or weekly report in which only some sources hit the limit still answers (those sources read `Garmin rate limit`), and the same 15 minutes start | Stop for at least 15 minutes, then try one call. With history search on, a rate limit also pauses the worker for 6 hours |
| The deployment keeps failing at startup; the log shows `launch: config error:` lines about `TRACING`, `OTEL_...`, `HISTORY_...`, `DATABASE_URL`, `ROLE`, `CHECKIN`, `CHECKIN_FORM`, `ANALYSIS_STORE`, `PLAN_TOOLS`, `PLAN_TRACKING`, `ACTIVITY_FEEDBACK`, `SKILLS` or `LOCAL_DB` | An optional feature's setting is wrong or incomplete: `TRACING=on` without an https `OTEL_EXPORTER_OTLP_ENDPOINT`, an `OTEL_...` variable the server sets itself, `HISTORY_SEARCH=on` without `DATABASE_URL` (or, in `full` mode, `HISTORY_TOKEN_KEY`), `CHECKIN=on` or `ANALYSIS_STORE=on` without `DATABASE_URL`, a plan switch without the one it needs, `ROLE=worker` without `HISTORY_SEARCH=on`, a switch that is not `on` or `off`, or an image built without `HISTORY=1`. No line shows a secret's value | Fix the variable the line names ([Settings](deploy-railway.md#settings)); to turn a feature off, delete its switch or set it to `off` |
| Tracing is on but the tracing service shows nothing | A wrong endpoint or auth header, or the service refuses the data. The server log has one `telemetry: export failed: <kind>` line per kind of failure every 10 minutes; tool calls are never slowed | Check `OTEL_EXPORTER_OTLP_ENDPOINT` and `OTEL_EXPORTER_OTLP_HEADERS` against your service's OTLP settings ([Tracing](tracing.md)) |
| The history tools are missing, or say the history is empty | `HISTORY_SEARCH` is off on the app, `HISTORY_FORGET` is still set, the worker or cron service is not running, or the backfill has not reached that far yet | Check the app's log for `history search: on`; delete `HISTORY_FORGET`; check the worker's log ([History worker](history-worker.md)). Refresh the tools list in claude.ai after turning it on |
| The worker's jobs wait with `token_stale` (`full` mode) | The worker reads the Garmin login the app stored in Postgres, and it is missing or expired | Use a Garmin tool once so the app refreshes the login, and check that `HISTORY_TOKEN_KEY` is the same on the app and the worker |
| A tool answers `Error: Garmin Connect did not answer ...` | A timeout, a network problem or an error on Garmin's side | Try again in a few minutes; check that connect.garmin.com works |
| A tool answers `Error: Garmin Connect did not answer when this server started ...`, and `/readyz` 503 has `"garmin_login":"retrying"` | Garmin was down, limited requests or blocked the server's address in the seconds the server started. The stored login is fine | Wait: the server tries again by itself, at most every 15 minutes (an hour after a rate limit) ([Maintenance](maintenance.md#garmin-did-not-answer-at-the-start-full-mode)) |
| Local install: a tool answers `Error: this server's time zone is missing or not a known name ...` (since 1.4.8) | `REPORT_TZ` (**Time zone** in the extension's settings) is empty or mistyped | Set an [IANA name](https://en.wikipedia.org/wiki/List_of_tz_database_time_zones), such as `Europe/London`, then restart Claude |
| A tool answers `Error: Internal server error (ref <ref>) ...` | A failure inside the server | Search the server log for `ref=<ref>`: that line has the tool, the original error and a traceback |
| A tool answers `Error: Invalid input: ...` | The client sent an argument the tool rejects | Fix the argument it names; dates are YYYY-MM-DD; a number argument (`min_km`, `k`, `feel`, ...) never takes `true` or `false` |
| Many tools answer `Invalid input: a Garmin request path was refused`, and the server log has `garmin path guard: this Garmin account's display name holds ...` at start-up | The account's display name holds `%`, `#`, `?`, `/` or `\`, which the server never puts into a Garmin request path | Change the display name in Garmin Connect (Settings, Profile), then restart the server |
| New tools missing in claude.ai | claude.ai keeps the tool list it saw when the connector was added | Customize → Connectors → your connector → **Refresh tools list**, then start a new chat. Check the tool is in `config/enabled-tools.txt` (in `key` mode, `config/enabled-tools-key.txt`) and deployed |
| A tool that the recipes or another guide name is missing | In `key` mode the server lists only the tools Garmin's Personal API can serve | Expected: [Tools](tools.md) lists the tools of each mode |
| The report says incomplete (`Incomplete data`) | Neither sleep nor Training Readiness had reached Garmin Connect when it was built | Open the Garmin Connect app to sync the watch; the routine's later runs fill the report in, or ask "How am I today?" |
| `deploy.sh` stops with "Could not read the service variables" | Railway was unreachable or the login expired; it stops before changing anything, so the owner secret is never replaced by accident | `railway whoami`, `railway login` if needed, then run it again |
| `deploy.sh` stops: `GARMIN_ENABLED_TOOLS` names tools that `GARMIN_AUTH=key` does not have | Key mode serves only the tools in `config/enabled-tools-key.txt`, and the server would refuse to start | Remove those names from `GARMIN_ENABLED_TOOLS` (or delete it: `railway variable delete GARMIN_ENABLED_TOOLS`), or keep `GARMIN_AUTH=full`; then run it again |
| `deploy.sh` stops at "Public domain" | The service has no Railway domain yet (or only a custom one) | Create one in the dashboard (Settings > Networking > Generate Domain), or set `PUBLIC_URL` to your custom domain; then run it again |
| Rides are classed hard too often | The cycling FTP stored in Garmin Connect is out of date, so ordinary power targets sit above 0.91 × FTP | Update your FTP in Garmin Connect; `thresholds_athlete` in the status shows the value used |

Each failed tool call writes one line to the server log:
`tool error: tool=<name> group=<group>: <original error>`, with `ref=<ref>` and a traceback
for internal errors. The original error is redacted: no tokens, keys or emails, no query strings,
and a Garmin request path keeps only its service (`/usersummary-service/…`); for bad input, a value of
yours the error quotes is shown as `?` (`date must be YYYY-MM-DD, got '?'`). A missing record
answers `No data: ...`, which is not an error.

## By platform

The four problems a new deploy meets most often, on each platform. The server log is the first
place to look on all of them.

### Railway

- **The health check fails, and the deploy never turns Active.** The health check path must be
  `/healthz`, never `/readyz` (in `full` mode `/readyz` answers 503 until the Garmin login). If the
  server log shows `launch: config error:` lines, fix the variable each line names
  ([Health check](deploy-railway.md#health-check), [Settings](deploy-railway.md#settings)).
- **The Garmin login or the sign-ins are gone after a redeploy.** The service has no volume at
  `/data`; the server log said `entrypoint: WARNING: no volume is mounted at /data`. Attach a
  volume with mount path `/data` (right-click the service on the project canvas), then log in to
  Garmin again on the setup page and reconnect Claude.
- **The log shows `EDGE_CLIENT_IP_HEADER=... cannot be trusted on Railway`.** Delete
  `EDGE_CLIENT_IP_HEADER`: on Railway the server reads `X-Real-IP` by itself.
- **A custom domain.** Set `PUBLIC_URL` to `https://<your domain>` before you add the connector.
  Without it the server names its `*.up.railway.app` address and claude.ai refuses the connector
  on your domain.

### Docker

- **The health check fails.** `docker compose ps` shows whether `app` is healthy, and
  `docker compose logs app` shows the `launch: config error:` lines. Fix `.env`, then
  `docker compose up -d --force-recreate app`. `./scripts/setup.sh --check` names what is wrong.
- **Is Garmin still working?** `./scripts/setup.sh --check` shows when the last Garmin call worked
  and when one last failed, and why
  ([Is Garmin still working?](garmin-login.md#is-garmin-still-working)).
- **Data lost.** The `coach-data` volume keeps the Garmin login and the sign-ins across restarts
  and upgrades. Only `docker compose down --volumes` deletes it: use a plain `docker compose down`
  ([Backup and restore](deploy-docker.md#backup-and-restore)).
- **The edge header error at start.** Keep `EDGE_CLIENT_IP_HEADER` as `compose.yaml` sets it.
- **The host name.** The tunnel's route (or your DNS record), `PUBLIC_URL` in `.env` and the
  connector URL must name the same host, with `https://` (see the table above).

### Render, Fly.io and Coolify

These guides are not yet tested on a real service.

- **The health check fails.** The template checks `/healthz`. Read the log (Render: the service's
  **Logs**; Fly.io: `fly logs`; Coolify: the resource's logs) for `launch: config error:` lines,
  most often a missing `REPORT_TZ`.
- **Data lost.** Render needs a paid instance for its disk, and the Blueprint makes one at
  `/data`. On Fly.io, `fly launch` must keep the `[mounts]` volume and `--ha=false` (one machine,
  one volume). In Coolify, the compose file's `coach-data` volume holds the data.
- **The edge header error at start.** Delete `EDGE_CLIENT_IP_HEADER` on Render and Fly.io: the
  server reads `CF-Connecting-IP` on Render and `Fly-Client-IP` on Fly.io by itself. In Coolify,
  keep the compose file's `X-Real-IP` ([A CDN in front](deploy-vps.md#a-cdn-in-front)).
- **A custom domain.** Set `PUBLIC_URL` to `https://<your domain>` before you add the connector
  ([Render](deploy-render.md#settings), [Fly.io](deploy-fly.md#settings)). In Coolify the domain
  you set on the service becomes `PUBLIC_URL`; write it with `https://`.
