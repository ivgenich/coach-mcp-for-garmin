# Deploy on Fly.io

Fly.io runs the server from the image each release publishes, on one machine with a volume for
the Garmin login and the sign-ins. Fly has no deploy button: you run a few `fly` commands, then the
browser setup page does the Garmin login.

> **Not yet tested on a real Fly.io app.** The sign-in rate limits on Fly.io rely on
> `Fly-Client-IP`, which Fly Proxy sets to the caller's address. Fly does not document that it
> replaces a value the caller sent. Until `scripts/test-edge-ip.sh` has passed on a Fly.io app
> (the date goes here), this guide is a preview, and the README marks it "Not yet tested".
> The maintainer does not test Fly.io on each release.

Below, `<app>` is the name you give the app: its address is `https://<app>.fly.dev`.

## Before you start

- **A Fly.io account with a payment method**, and `flyctl`
  ([install](https://fly.io/docs/flyctl/install/)), signed in with `fly auth login`.
- **Turn on two-factor authentication for Fly.io.** Anyone with your Fly account can read the
  volume, and with it your Garmin login.
- **openssl** (macOS and Linux have it), to make the owner secret.
- **Your time zone** as an IANA name, such as `Europe/London`
  ([list](https://en.wikipedia.org/wiki/List_of_tz_database_time_zones)).
- **Your Garmin mode**, `full` (the default) or `key`: see [Garmin modes and login](garmin-login.md).
- Cost at the time of writing: a shared-cpu-1x machine with 1 GB of memory, about $6.70 a month,
  plus $0.15 a month for the 1 GB volume ([Fly pricing](https://fly.io/docs/about/pricing/)).
- History search and training plans are not set up on Fly.io: use [Railway](deploy-railway.md) or
  [Docker](deploy-docker.md) for them.
- The [morning check-in](tools.md#morning-check-in) and the
  [stored activity analyses](tools.md#stored-activity-analyses) need the `-history` image and a Postgres
  `DATABASE_URL`, which this guide does not set up.

## 1. Create the app

In a new, empty folder:

```bash
fly launch --from https://github.com/ivgenich/coach-mcp-for-garmin --copy-config --no-deploy --ha=false
```

It copies the repository's `fly.toml` (the published image, a volume at `/data`, the health check
`/healthz`, always on) and asks for the app's name and region. `--ha=false` matters: by default
Fly makes a second machine with a volume of its own, which would mean two sign-in databases and two
Garmin logins. `--no-deploy` leaves time to set the two values below first.

## 2. Set the time zone

```bash
fly secrets set REPORT_TZ=Europe/London
```

Use your own zone. It is not a secret; `fly secrets set` only saves editing `fly.toml` (a
`REPORT_TZ = "Europe/London"` line under `[env]` does the same).

## 3. Make the owner secret, save it, then set it

Fly cannot show a secret's value again, so save it before you set it. The first line prints a new
random secret; copy it into your password manager **before** you run the second line:

```bash
s=$(openssl rand -base64 33); printf '%s\n' "$s"
printf 'OWNER_SECRET=%s\n' "$s" | fly secrets import; unset s
```

The secret never appears on a command line or in a file (the folder `fly launch` made may be a
git checkout, and a file there is one `git add` away from a public commit). It stays in your
terminal's scrollback until you clear it. If you lose it, make a new one the same way: that signs
every Claude app out ([Rotate the owner secret](maintenance.md#rotate-the-owner-secret)).

## 4. Deploy

```bash
fly deploy
```

It pulls the image, creates the volume and waits for the health check. `fly status` shows one
machine, started.

## 5. Log in to Garmin on the setup page

1. Open `https://<app>.fly.dev/setup` (type the address yourself, not from a link someone sent
   you), and type the owner secret.
2. `full` mode: type your Garmin email and password, then the code Garmin sends, if it asks.
   `key` mode (set `GARMIN_AUTH = "key"` in `fly.toml` and `fly deploy` first): paste your Garmin
   Personal API key.
3. The page says **Garmin connected** and the server restarts by itself to load the login.

[The setup page](garmin-login.md#the-setup-page) explains each step and its limits. Without the
setup page (`SETUP_PAGE=off`): `fly ssh console`, then `garmin-mcp-auth --token-path /data/tokens`
inside it, `exit`, and `fly machine restart`.

## 6. Connect Claude

The setup page's last step shows the **connector URL**, `https://<app>.fly.dev/mcp`. Add it to
Claude as a custom connector and sign in with the owner secret: [Connect Claude](connect-claude.md).

## Settings

The server takes its address, `https://<app>.fly.dev`, from `FLY_APP_NAME`, which Fly sets. With a
custom domain, set `PUBLIC_URL` to `https://<your domain>` (`fly secrets set PUBLIC_URL=...`)
before you add the connector: otherwise the sign-in names the `fly.dev` address and Claude refuses
the connector on your domain. The other settings are the ones in
[Settings](deploy-railway.md#settings); secrets go in with `fly secrets import` as above, the rest
under `[env]` in `fly.toml`.

Don't set `EDGE_CLIENT_IP_HEADER`. On Fly.io the server reads the caller's address from
`Fly-Client-IP` and refuses any other header there: Fly sets neither `X-Real-IP` nor
`CF-Connecting-IP`, so a caller's own value would reach the server and get past the sign-in rate
limits. Don't put a CDN or another proxy in front of the app either: `Fly-Client-IP` would then
hold the proxy's address, every caller would share it, and a stranger could use up the sign-in
limits for everyone. Your own other apps in the same Fly organization can reach the server over
Fly's private network with any header.

## Updates

After reading the [CHANGELOG](../CHANGELOG.md), change the tag in `fly.toml`
(`image = "ghcr.io/ivgenich/coach-mcp-for-garmin:<new version>"`) and run `fly deploy`. The volume
keeps the Garmin login and the sign-ins, so Claude stays connected.

The volume lives on one host. Fly snapshots it once a day and keeps the snapshots for 5 days
(`fly volumes snapshots list`).

## Remove

`fly apps destroy <app>` deletes the machine and the volume with the Garmin login on it. Then
remove the connector in claude.ai.
