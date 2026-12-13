# Deploy on a VPS or Coolify

Two ways to run the server on a machine you rent, from the image each release publishes: a plain
VPS with Docker, where a Caddy container gets the certificate, or a server that runs Coolify,
whose own proxy does. Both end on the browser setup page and the connector URL.

## A plain VPS

Any VPS with Docker works: Hetzner, a DigitalOcean Droplet, and others. This is the Docker path
with a domain pointed at the server ([Deploy with Docker](deploy-docker.md), HTTPS choice 2), here
as a short walk-through; that page has the details.

1. **A VPS with 1 GB of memory** (2 GB with history search) running a current Linux, with Docker
   and the Compose plugin ([Requirements](deploy-docker.md#requirements)).
2. **A DNS A record** for your host name, such as `coach.example.com`, with the VPS's public IPv4
   address ([2b. Point your domain at this server](deploy-docker.md#2b-point-your-domain-at-this-server)).
3. **Open ports 80 and 443**, for example with `sudo ufw allow 80,443/tcp`, and in your provider's
   cloud firewall too if it has one.
4. **Get the files at the newest release**, on the VPS:

   ```
   git clone https://github.com/ivgenich/coach-mcp-for-garmin.git
   cd coach-mcp-for-garmin
   git checkout vX.Y.Z
   ```

   Use the newest release tag from the repository's **Releases** page in place of `vX.Y.Z`.
5. **Run `./scripts/setup.sh`** and answer `2` (a domain pointed at this server), your host name,
   your Garmin mode and your time zone ([3. Run setup.sh](deploy-docker.md#3-run-setupsh)). It
   pulls the published image (nothing is built on the VPS), starts the server and the Caddy edge,
   and prints your owner secret once: save it in your password manager.
6. **Log in to Garmin**: open `https://<your-host>/setup`, type the owner secret, then your Garmin
   password and code, or paste the key ([The setup page](garmin-login.md#the-setup-page)).
7. **Connect Claude** with the connector URL the setup page shows, `https://<your-host>/mcp`
   ([Connect Claude](connect-claude.md)).

Updates: `./scripts/setup.sh --upgrade vX.Y.Z` ([How to update](updates.md#how-to-update)).

### DigitalOcean

Use a Droplet: a Basic Droplet with 1 GiB of memory costs about $6 a month at the time of writing
([DigitalOcean pricing](https://www.digitalocean.com/pricing/droplets)). Then follow the steps
above. If the Droplet has a DigitalOcean Cloud Firewall, allow inbound TCP 80 and 443 there as
well as in `ufw`.

DigitalOcean's App Platform does not work for this server: it has no volumes, and files written
in the container are lost on every deploy, so the Garmin login and the sign-ins would be lost
with them.

## Coolify

Coolify's proxy (Traefik) ends HTTPS, so the server runs without the Caddy edge and without a
tunnel, from `deploy/coolify/compose.yaml`.

> **Not yet tested on a real Coolify server.** The file relies on two things Coolify's
> documentation describes but that were not yet run end to end: `SERVICE_URL_APP_8080` is the
> domain's `https://` address with no port, and Traefik replaces a caller's own `X-Real-IP` with
> the address that connected. Run `scripts/test-edge-ip.sh` against your server once it is up.
> The maintainer does not test Coolify on each release.
>
> The file is for Coolify's default proxy, Traefik, only. Coolify can run Caddy as its proxy
> instead, which may pass a caller's own `X-Real-IP` through and so let anyone dodge the sign-in
> limits: with that proxy, run `scripts/test-edge-ip.sh` before you rely on the server.

1. In Coolify: your project, **New Resource**, **Docker Compose Empty** (or **Docker Compose**),
   and paste the contents of `deploy/coolify/compose.yaml` from the release you want.
2. Set the service's domain as `https://<your-host>` (with `https://`, not `http://`: the server
   refuses a plain-http address). Point that host name's DNS record at the Coolify server.
3. In **Environment Variables**, set `REPORT_TZ` to your IANA time zone, such as `Europe/London`.
   Coolify fills in the owner secret (`SERVICE_PASSWORD_64_OWNERSECRET`) by itself. To use `key`
   mode, set `GARMIN_AUTH` to `key`.
4. **Deploy**, and wait until the health check passes.
5. Read the owner secret in the environment editor (`SERVICE_PASSWORD_64_OWNERSECRET`) and save it
   in your password manager. Anyone who can open this resource in Coolify can read it.
6. **Log in to Garmin**: open `https://<your-host>/setup`, type the owner secret, then your Garmin
   password and code, or paste the key ([The setup page](garmin-login.md#the-setup-page)).
7. **Connect Claude** with the connector URL the setup page shows, `https://<your-host>/mcp`
   ([Connect Claude](connect-claude.md)).

Coolify itself needs a server with about 2 CPUs and 2 GB of memory
([Coolify](https://coolify.io/docs)). Updates: change the image tag in Coolify's compose editor to
the new release, after reading the [CHANGELOG](../CHANGELOG.md), and redeploy; the volume keeps the
Garmin login and the sign-ins.

The [morning check-in](tools.md#morning-check-in) and the
[stored activity analyses](tools.md#stored-activity-analyses) need the `-history` image and a Postgres
`DATABASE_URL`, which `deploy/coolify/compose.yaml` does not have.

## A CDN in front

With Cloudflare's proxy (the orange cloud) or another CDN in front of the server, every caller
reaches it from the CDN's few addresses. The address the server keys its sign-in rate limits on
then names the CDN, every caller shares the same limits, and a stranger can use them up for
everyone.

- **Plain VPS:** keep the host name's DNS record "DNS only" (no CDN proxy). The Caddy edge writes
  the address that connected to it into `CF-Connecting-IP` and drops what the caller sent, so a
  CDN in front cannot be told apart from its callers there.
- **Coolify:** keep it "DNS only" too, or, with Cloudflare's proxy on, change
  `EDGE_CLIENT_IP_HEADER` in the compose file to `CF-Connecting-IP` **and** let only Cloudflare's
  addresses reach ports 80 and 443 (a firewall rule on the server or at your provider). Without
  that second part anyone could send `CF-Connecting-IP` straight to the server and forge it.
