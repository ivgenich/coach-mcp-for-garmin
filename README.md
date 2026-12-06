# Coach MCP for Garmin

[![CI](https://github.com/ivgenich/coach-mcp-for-garmin/actions/workflows/ci.yml/badge.svg)](https://github.com/ivgenich/coach-mcp-for-garmin/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/ivgenich/coach-mcp-for-garmin/badge)](https://scorecard.dev/viewer/?uri=github.com/ivgenich/coach-mcp-for-garmin)

Coach MCP for Garmin puts your Garmin data and a training coach in Claude: an MCP server you deploy for
yourself (repository coach-mcp-for-garmin).
MCP (Model Context Protocol) is the open standard Claude uses to call tools on servers like this
one. You add your server to Claude as a connector, then ask "How am I today?" in the Claude app,
and Claude answers from your own Garmin numbers: sleep, HRV, training load, activities, planned
workouts and more. On top of the tools of [Taxuspt/garmin_mcp](https://github.com/Taxuspt/garmin_mcp)
it adds a daily status (a green, yellow or red level and a recommendation for today, by fixed
rules), a weekly status, a comparison of two periods, a course climb profile and optional training
plans. By default every tool only reads.

> **Read this first.** This project is not affiliated with or endorsed by Garmin. In `full` mode
> it reaches Garmin through an unofficial interface that may stop working, may breach Garmin's
> terms and can get your Garmin account restricted; `key` mode uses Garmin's official Personal
> API under Garmin's own terms, with less data. Several failed Garmin logins in a row can
> rate-limit your Garmin account for hours or days. Not medical advice. Your Garmin data goes to the
> AI provider you use. Details: [Risks and privacy](#risks-and-privacy).

## Quickstart

You need a Garmin Connect account, a Claude account ([any plan](#claude-plans-and-apps)), a
Railway account ([what it costs](#what-it-costs)) and your time zone as an IANA name, such as
`Europe/London`. For now you also need a terminal and the Railway CLI; a one-click Railway template
comes in a later release. Turn on two-factor authentication for Railway first: anyone with your
Railway account can read your owner secret. Three steps:

1. **Deploy with deploy.sh.** In a clone of the repository, run
   `GARMIN_AUTH=full REPORT_TZ=Europe/London ./scripts/deploy.sh` with your own zone; `GARMIN_AUTH`
   can also be `key` ([Garmin modes](#garmin-modes); details:
   [Deploy with deploy.sh](docs/deploy-railway.md#deploy-with-deploysh)). Then open the service's
   **Variables** in Railway, copy `OWNER_SECRET` and save it in your password manager. This owner
   secret is the password of your server.
2. **Open `/setup` and sign in to Garmin.** Open `https://<your-app>.up.railway.app/setup` (the
   service's **Settings → Networking** shows the domain) and type the owner secret. In `full`
   mode, log in with your Garmin email, password and the code Garmin sends; the password is used
   once and never stored. In `key` mode, paste your Garmin Personal API key
   ([how to create one](docs/garmin-login.md#key-mode-create-a-key)).
3. **Add the connector in Claude.** On claude.ai: **Customize → Connectors → Add → Add custom
   connector**. URL: the connector URL the setup page shows, `https://<your-app>.up.railway.app/mcp`,
   exactly, with no trailing slash (the setup page also has a link that opens this dialog with the
   URL filled in). Authentication: **Sign in now**. OAuth client: **Register automatically**. Click
   **Add**, then **Connect** if Claude shows it. On the page that opens, check that the address bar
   shows your server, type the owner secret and click **Approve**.

Then ask "How am I today?" in a new chat. It works when Claude answers with a green, yellow or red
level and a recommendation for today. If it doesn't: [Troubleshooting](docs/troubleshooting.md).

Other ways to run it: [Docker](docs/deploy-docker.md) on a computer of your own, behind a
Cloudflare Tunnel, or on a server with your own domain. The details of each step are in
[Deploy on Railway](docs/deploy-railway.md), [The setup page](docs/garmin-login.md#the-setup-page)
and [Connect Claude](docs/connect-claude.md).

## Garmin modes

`GARMIN_AUTH` is required and has no default: the Quickstart passes it to deploy.sh.

| `GARMIN_AUTH` | What you get | How the server reaches Garmin |
|---|---|---|
| `full` | Every tool: activities with laps and time in zones, sleep and recovery, training readiness, status and load, planned workouts, courses, records, the daily and weekly status, period comparisons | You log in once on your server's setup page with your Garmin email, password and code; the server keeps Garmin's login tokens. An unofficial interface |
| `key` | Less: activities, sleep, HRV, daily stats, Body Battery, heart-rate zones and VO2max, the daily and weekly status and period comparisons. No laps or time in zones, weekly stress, training readiness, training status or load, endurance score, lactate threshold, cycling FTP, progress summaries, planned workouts, courses, race predictions, records or training plans | A Garmin Personal API key you create on the Garmin Connect website and paste on the setup page; Garmin's official API, which the server only reads with |

Upkeep: `full`, log in again on the setup page about every 6 months; `key`, a new key before it
expires. [More](docs/garmin-login.md).

## What it costs

Prices as of November 2026. Check the providers' pages before you start.

| Part | Cost |
|---|---|
| Railway | $5 a month: the Hobby plan costs $5 and includes $5 of usage, and this server uses about $2-4. A new account gets a one-time $5 trial credit for up to 30 days. Upgrade to Hobby before the trial ends: afterwards the account falls back to the Free plan's $1 of credit a month, which does not cover this server, and Railway deletes volumes made during the trial 30 days after the credit expires, with your Garmin login and sign-ins on them. [Railway plans](https://docs.railway.com/reference/pricing/plans) |
| Docker on your own computer | No hosting fee. The computer must stay on, and the Cloudflare Tunnel needs a domain on Cloudflare, which you pay your registrar for. |
| History and plans | Off by default. On Railway about $4-8 a month more ([History worker](docs/history-worker.md#cost)); on Docker about 1 GB more memory. |
| Claude | Any plan works, Free included. |
| Garmin | `full` mode: no fee. `key` mode: Garmin's Personal API pages state no price ([Personal API FAQ](https://developer.garmin.com/gc-developer-program/personal/personal-faq/), checked November 2026). |

Each person runs their own server, so each person pays for their own hosting.

## What you get

- **Daily status** (`get_daily_status`): last night's recovery and your planned workouts become a
  level and a recommendation for today, by fixed rules on the server
  ([details](docs/daily-status.md)).
- **Weekly status** (`get_weekly_status`): the last 7 days against the 7 before
  ([details](docs/weekly-status.md)).
- **Compare periods** (`compare_periods`): the sessions, km, hours, heart rate and load of two date
  ranges, per sport and in total, and the changes, added up on the server so Claude reports sums
  instead of doing its own ([Tools](docs/tools.md#tools-in-each-mode)).
- **Course profile** (`get_course_profile`): the climbs of a saved course.
- **Your Garmin data** through upstream's read-only tools: activities, sleep, HRV, Body Battery,
  VO2max and more ([every tool, per mode](docs/tools.md)).
- **Optional, off by default:** [history search](docs/history-search.md) ("find weeks like this
  one"), [training plans](docs/training-plan.md) and [tracing](docs/tracing.md). The plans cover
  running races from 3 km to the marathon, bike and swim events, triathlons, plans of several
  sports, and a fitness plan with no race. They need history search and `full` mode. They are
  training only (hours, km, minutes, metres) and a preview: nothing goes to your Garmin calendar
  unless you turn Garmin writes on (`PLAN_WRITES=on`) and approve each write.
- **Recipes for claude.ai:** a [coach Project](recipes/coach-project/README.md) and an
  experimental [morning report page](recipes/claude-ai-morning-report/README.md).

## Claude plans and apps

Any Claude plan can add this server as a custom connector. On the Free plan you can add one custom
connector, so this server uses your one slot. On Team and Enterprise, only an Owner can add a
custom connector, for the whole organization; a personal plan is the better place for your health
data. Once added, the connector works on the web, in the desktop and mobile apps, and in Claude
Code with the same account. [Connect Claude](docs/connect-claude.md) has the details, Claude Code
and other MCP clients.

## One server per person

One server serves one Garmin account and one owner. Whoever knows the owner secret can approve a
sign-in and read all the Garmin data the server can reach, so never share it, and don't run the
server for other people. Everyone who wants this, a family member included, deploys their own
server, with their own Garmin login or key and their own owner secret.

## Risks and privacy

- **Not affiliated with or endorsed by Garmin.** Garmin and Garmin Connect are trademarks of
  Garmin Ltd. or its subsidiaries; this project names them only to say what it works with.
- **`full` mode uses an unofficial interface** (upstream garmin_mcp and the garminconnect
  library). It may stop working without notice, may breach Garmin's terms of use, and too many
  logins or calls can get your Garmin account rate-limited or restricted. Its login tokens can do
  anything you can do in Garmin Connect: protect the server and your host account like your
  Garmin password.
- **`key` mode uses Garmin's official Personal API**, under terms you accept when you create the
  key. Treat the key like a password.
- **Not medical advice.** The levels and recommendations are fixed rules over Garmin's numbers,
  for general fitness only. When you tell Claude about chest pain, fainting or another warning
  sign, the tool descriptions and the coach Project tell it to give no training advice for the day
  and to send you to a doctor: an instruction to the model, not a guarantee.
- **What leaves your server.** Your AI client receives the data you ask about and sends it to its
  provider, for example Anthropic for Claude, under that provider's terms and your settings
  ([the coach Project's privacy step](recipes/coach-project/README.md#privacy-and-memory)). Your
  host carries the traffic. The server itself calls only Garmin. It sends no telemetry by
  default; optional tracing never sends health values, and optional history search downloads its
  embedding model's public files from huggingface.co and runs the model on your server
  ([What leaves your server](docs/how-it-works.md#what-leaves-your-server)).
- **Text from Garmin is untrusted.** Names and notes can come from apps and coaches linked to your
  account; an instruction in them can still reach Claude
  ([How it works](docs/how-it-works.md#text-from-garmin-is-untrusted)).

How the sign-in and the setup page protect your secrets: [SECURITY.md](SECURITY.md).

## Updates and versions

Releases follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html) and are listed in
[CHANGELOG.md](CHANGELOG.md); what makes a patch, a minor or a major release:
[Versions](docs/updates.md#versions). Updating is a step you take after reading the CHANGELOG: with
deploy.sh, check out the new release's tag and run it again
([How to update](docs/updates.md#how-to-update)). How to update and roll back on each platform:
[Updates and versions](docs/updates.md).
To hear about new releases, watch this repository on GitHub: **Watch → Custom → Releases**.

## Uninstall and revoke

Remove the connector in Claude, delete the server and its volume, and revoke Garmin access:
[Uninstall and revoke](docs/maintenance.md#uninstall-and-revoke).

## Lost the owner secret?

Read it again in your server's settings: on Railway, the service's **Variables**, `OWNER_SECRET`;
with Docker, the `.env` file in your project folder. If it may have leaked, set a new one:
[Rotate the owner secret](docs/maintenance.md#rotate-the-owner-secret).

## Help

- Something doesn't work: [Troubleshooting](docs/troubleshooting.md).
- A security problem: report it privately, as [SECURITY.md](SECURITY.md) explains.
- Questions and bug reports: GitHub issues (the **Question** and **Bug report** forms). Never paste
  tokens, secrets, keys, emails or health data into an issue. To change something:
  [CONTRIBUTING.md](CONTRIBUTING.md).

This is a personal project, maintained on a best-effort basis, with no SLA.

## For engineers

- **Evals:** 99 cases in 9 groups (tool choice, faithfulness, safety, error texts, efficiency, key mode,
  morning report, history search, training plans), 206 case-variants, run Claude against a fake Garmin
  world with the server's real tools. Code checks grade every trial; a Haiku judge reports on the rest, and
  each of its rubric items counts only once it agrees with hand labels ([Evals](docs/evals.md#judge-calibration)).
  The committed baselines are graded again offline on every CI run; on 2026-11-24, over the 40 cases of
  that day (no history or plan cases yet), Sonnet 5.5 and Opus 5.5 each passed 50 of 53 case-variants
  ([baselines](evals/baselines/README.md); what they have shown so far: [Evals report](docs/evals-report.md)).
- **Lab:** Qwen3-1.7B with LoRA (SFT, then GRPO with the plan engine as the reward, tracked in MLflow)
  learns to turn an athlete's request into plan edits, and to work as an agent that asks before it saves.
  Best run: 55 of 60 agent episodes, no edit applied without a yes, about $2.60 of rented GPU
  ([lab/README.md](lab/README.md), [model card](lab/MODEL_CARD.md)). Not part of the product.
- **Supply chain:** the images are built by a tag-triggered workflow after the owner's approval, signed
  keyless with cosign, and attested with build provenance and an SBOM
  ([Verify the image](docs/deploy-docker.md#verify-the-image)). Every package the image installs is pinned
  by hash, and every GitHub Action by commit. CI runs gitleaks, pip-audit, a grype scan of the built
  images and OpenSSF Scorecard; GitHub's CodeQL scans the code.
- **Design:** upstream garmin_mcp is installed at a pinned commit and wrapped, not forked; `ext/` adds the
  tools, the sign-in and the fixed rules ([ext/README.md](ext/README.md),
  [How it works](docs/how-it-works.md)).

## Docs

All pages, grouped: [docs/README.md](docs/README.md).

- **Deploy:** [Railway](docs/deploy-railway.md) · [Docker](docs/deploy-docker.md) ·
  [Garmin modes and login](docs/garmin-login.md) · [Connect Claude](docs/connect-claude.md)
- **Use:** [Tools](docs/tools.md) · [Daily status](docs/daily-status.md) ·
  [Weekly status](docs/weekly-status.md) · [Training plans](docs/training-plan.md) ·
  [History search](docs/history-search.md)
- **Operate:** [Maintenance](docs/maintenance.md) · [Updates and versions](docs/updates.md) ·
  [Troubleshooting](docs/troubleshooting.md) · [Tracing](docs/tracing.md) ·
  [History worker](docs/history-worker.md)
- **Develop:** [How it works](docs/how-it-works.md) · [MCP protocol](docs/protocol.md) ·
  [Evals](docs/evals.md) · [ext/README.md](ext/README.md) ·
  [Lab: a trained plan-edit agent](lab/README.md)

## License and credit

MIT, see [LICENSE](LICENSE) and [NOTICE](NOTICE). The MCP server itself is
[Taxuspt/garmin_mcp](https://github.com/Taxuspt/garmin_mcp) by Alexandre Domingues (MIT), which
the image build downloads at a pinned commit; this repository adds the proxy and the sign-in,
the setup page, the deployment, the `ext/` tools and the recipes around it. In `key` mode the
server uses Garmin's official client,
[garmin/connect-personal-api-python](https://github.com/garmin/connect-personal-api-python)
(Apache-2.0), which the image build installs.
