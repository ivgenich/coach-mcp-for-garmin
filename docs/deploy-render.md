# Deploy on Render

Render runs the server from the image each release publishes, with a small disk for the Garmin
login and the sign-ins. The Blueprint in the repository (`render.yaml`) sets everything but your
time zone. You need no terminal: the browser setup page does the Garmin login.

> **Not yet tested on a real Render service.** The sign-in rate limits on Render rely on
> `CF-Connecting-IP`, which Render's edge (Cloudflare) writes and which a caller cannot forge.
> Render does not document this; community measurements show it. Until
> `scripts/test-edge-ip.sh` has passed on a Render service (the date goes here), this guide is a
> preview, and the README marks it "Not yet tested".
> The maintainer does not test Render on each release.

Below, `<name>.onrender.com` stands for your service's address: Render shows it on the service's
page.

## Before you start

- **A Render account with a payment method.** A disk needs a paid instance: the Blueprint picks
  Starter (0.5 CPU, 512 MB, about $7 a month at the time of writing) plus about $0.25 a month for
  the 1 GB disk ([Render pricing](https://render.com/pricing)).
- **Turn on two-factor authentication for Render.** Anyone with your Render account can read your
  owner secret in the dashboard.
- **Your time zone** as an IANA name, such as `Europe/London` or `America/New_York`
  ([list](https://en.wikipedia.org/wiki/List_of_tz_database_time_zones)).
- **Your Garmin mode**, `full` (the default: your Garmin password and MFA code, once, on the setup
  page) or `key` (a Garmin Personal API key): see [Garmin modes and login](garmin-login.md).
- History search and training plans are **not** available on Render: they need a worker, a cron
  job and Postgres with pgvector, which the Blueprint does not make. Use
  [Railway](deploy-railway.md) or [Docker](deploy-docker.md) for them.
- The [morning check-in](tools.md#morning-check-in) and the
  [stored activity analyses](tools.md#stored-activity-analyses) need the `-history` image and a Postgres
  `DATABASE_URL`, which this Blueprint does not have.

## Deploy with the button

1. Open the **Deploy to Render** link:
   `https://render.com/deploy?repo=https://github.com/ivgenich/coach-mcp-for-garmin`.
   Render reads `render.yaml` from the repository and shows one web service, `coach-mcp-for-garmin`, with
   a disk.
2. Type your time zone in `REPORT_TZ`. Leave the other values as they are. Render generates the
   owner secret (`OWNER_SECRET`) itself.
3. Press **Deploy Blueprint** (or **Apply**). Render pulls the image and starts it; the first
   deploy takes a few minutes and is done when the health check (`/healthz`) passes.
4. Turn the Blueprint's sync off: in the dashboard open **Blueprints**, the Blueprint the button
   made, its **Settings**, and set **Auto Sync** to **No**. Or delete the Blueprint and keep the
   service. Render syncs a Blueprint by default: it updates the resources every time the Blueprint
   file changes in the repository and overwrites the dashboard changes that conflict with it. While
   this Blueprint stays linked to the repository, a change to `render.yaml` (each release changes
   its image tag) can redeploy your service and put back the file's values over yours, such as
   `GARMIN_AUTH` or the image tag. Render does not document whether a Blueprint made by the
   **Deploy to Render** button stays linked to the repository, so turn it off either way.
5. Read the owner secret: the service's page, **Environment**, `OWNER_SECRET`, the eye icon. Copy
   it into your password manager now. The setup page asks for it, and so does the sign-in page
   every time a Claude app connects.

The region cannot be changed after the service exists; `render.yaml` leaves it at Render's
default. To use another region, pick it on the Blueprint page if Render offers it there, or
create the service again.

To use `key` mode, change `GARMIN_AUTH` to `key` on the Blueprint page (or later under
**Environment**, then redeploy; with the Blueprint's Auto Sync off, so that no sync puts `full`
back). The key itself is pasted on the setup page, never in a variable.

## Log in to Garmin on the setup page

1. Open `https://<name>.onrender.com/setup` from the service's page (not from a link someone sent
   you), and type the owner secret.
2. `full` mode: type your Garmin email and password, then the code Garmin sends, if it asks.
   `key` mode: paste your Garmin Personal API key.
3. The page says **Garmin connected** and the server restarts by itself to load the login.

[The setup page](garmin-login.md#the-setup-page) explains each step and its limits. Without the
setup page (`SETUP_PAGE=off`), open the service's **Shell** tab and run
`garmin-mcp-auth --token-path /data/tokens`, then restart the service from the dashboard.

## Connect Claude

The setup page's last step shows the **connector URL**, `https://<name>.onrender.com/mcp`. Add it
to Claude as a custom connector and sign in with the owner secret: [Connect Claude](connect-claude.md).

## Settings

The server takes its address from `RENDER_EXTERNAL_URL`, which Render sets. With a custom domain,
set `PUBLIC_URL` to `https://<your domain>` under **Environment** before you add the connector:
otherwise the sign-in names the `onrender.com` address and Claude refuses the connector on your
domain. The other settings are the ones in [Settings](deploy-railway.md#settings); set them
under **Environment**.

Don't set `EDGE_CLIENT_IP_HEADER`. On Render the server reads the caller's address from
`CF-Connecting-IP` and refuses any other header there: Render adds a caller's own
`X-Forwarded-For` to the one it sends, and does not document `X-Real-IP`, so a caller could
forge either and get past the sign-in rate limits. Two limits remain: your own other services in the
same Render account can reach the server over Render's private network with any header, and a
CDN or proxy put in front of Render makes every caller share a few addresses.

## Updates

A new version is your click: `render.yaml` turns the service's automatic deploys off, and the
deploy steps turn the Blueprint's Auto Sync off. If you skipped that, a release that changes
`render.yaml` can redeploy your service and reset its settings: set **Auto Sync** to **No** now.
After reading the [CHANGELOG](../CHANGELOG.md), change the image tag: the service's **Settings**,
**Image URL**, `ghcr.io/ivgenich/coach-mcp-for-garmin:<new version>`, save, then **Manual
Deploy**. The disk keeps the Garmin login and the sign-ins, so Claude stays connected.

A service deployed before 1.2.4 is named `garmin-coach` (1.2.4 renamed the Blueprint's service to
`coach-mcp-for-garmin`): keep it, its name and its address. If its Blueprint's Auto Sync is still
**Yes**, set it to **No** before you update, or Render may create a second service under the new name,
with a new disk and a new owner secret.

Render snapshots the disk once a day and keeps the snapshots for 7 days.

## Remove

Delete the service in the dashboard; its disk and the Garmin login on it go with it. Then
remove the connector in claude.ai, and if you used `full` mode, change your Garmin password if
you think the login could have leaked ([How it works, Security](how-it-works.md#security)).
