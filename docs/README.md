# Coach MCP for Garmin docs

Every page of Coach MCP for Garmin, grouped by what you want to do. New here? Start with the
[Quickstart](../README.md#quickstart).

## Deploy

| Page | What it covers |
|---|---|
| [Deploy with Docker](deploy-docker.md) | Docker Compose on your own computer behind a Cloudflare Tunnel, or with a domain pointed at it; the image and how to verify it |
| [Deploy on a VPS or Coolify](deploy-vps.md) | A rented server with Docker, a DigitalOcean Droplet, Coolify. Coolify is not yet tested |
| [Deploy on Fly.io](deploy-fly.md) | `fly launch` from the repository. Not yet tested |
| [Deploy on Railway](deploy-railway.md) | `scripts/deploy.sh` (the Railway template is not published yet), the settings, the health check |
| [Deploy on Render](deploy-render.md) | The Render Blueprint. Not yet tested |
| [Garmin modes and login](garmin-login.md) | `full` or `key`, the setup page, the login in a terminal, the key |
| [Connect Claude](connect-claude.md) | claude.ai, Team and Enterprise, the apps, Claude Code, other MCP clients |
| [Local install](local-install.md) | No server: the `.mcpb` bundle for Claude Desktop or one `uvx` line for Claude Code, the Garmin login, what works locally, where the tokens live |
| [Local database](local-database.md) | Optional, local install only: one SQLite file in place of Postgres for the plans, the check-ins and the stored analyses |

The Render, Fly.io and Coolify guides are previews: the sign-in rate limits there rely on a
client-IP header that `scripts/test-edge-ip.sh` has not yet checked on a real service. Railway and
Docker are the tested paths.

## Use

| Page | What it covers |
|---|---|
| [Tools](tools.md) | Every tool in each mode, how to turn tools off, and the optional morning check-in |
| [Daily status](daily-status.md) | What `get_daily_status` returns, its rules, calibration |
| [Weekly status](weekly-status.md) | What `get_weekly_status` returns, and its rules |
| [Analyze one activity](analyze-activity.md) | What `analyze_activity` returns: reps against the planned targets, sets, pool lengths, and its rules |
| [Training plans](training-plan.md) | Optional: plan previews, the fitness plan, Garmin writes, tracking and the weekly review, the plan rules |
| [Skills](skills.md) | On by default (`SKILLS=off` turns them off): workflow guides for Claude served over MCP, which clients support them |
| [History search](history-search.md) | Optional: the history tools, what is stored (the check-ins too), retrieval quality, forgetting |

## Operate

| Page | What it covers |
|---|---|
| [Maintenance](maintenance.md) | Garmin re-login, key renewal, new secrets and tokens, a backup before a deploy, the pre-race freeze, uninstall and revoke |
| [Updates and versions](updates.md) | What's new, versions, the public API, updating, rolling back |
| [What was new in 1.2](updates-1.2.md) | The releases from 1.2.0 to 1.2.8 |
| [Troubleshooting](troubleshooting.md) | Symptoms, causes and fixes, and the common problems on each platform |
| [Tracing](tracing.md) | Optional: traces and metrics with no health values, the dashboard and alerts |
| [History worker](history-worker.md) | Optional: the Postgres, worker and scheduler services, the job queue |

## Develop

| Page | What it covers |
|---|---|
| [How it works](how-it-works.md) | Architecture, the sign-in, security, what leaves your server |
| [MCP protocol](protocol.md) | Protocol versions, server instructions, checking a deploy |
| [Evals](evals.md) | How a Claude model behaves with the tools: cases, running, cost, results |
| [Claude surface check](claude-surface-check.md) | A 20-30 minute manual pass on claude.ai web, iOS and Android: instructions, deferred tools, cut descriptions, forms, skills and apps, the client log line |
| [Case study](evals-case-study.md) | One page: what the evals caught, before and after, and what they cannot say |
| [Evals report](evals-report.md) | What the evals have shown so far, dated: the baselines, the judge, the failures, the known gaps |
| [ext/README.md](../ext/README.md) | The modules and the tests |
| [Own-history backtest](backtest.md) | An offline lab script: the daily flags replayed over your stored days and set against your check-ins, and a candidate illness rule scored; what the numbers can and cannot say |
| [Lab](../lab/README.md) | A learning project: a small open model trained to turn requests into plan edits, with the plan engine as the reward; not part of the product |

Also: [SECURITY.md](../SECURITY.md), [CONTRIBUTING.md](../CONTRIBUTING.md) and
[CHANGELOG.md](../CHANGELOG.md).
