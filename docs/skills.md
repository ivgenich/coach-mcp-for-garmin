# Skills

On by default from 1.4.2 (opt-in with `SKILLS=on` in 1.4.0 and 1.4.1). The server also serves a few workflow
guides for Claude, as Agent Skills over MCP: short `SKILL.md` texts that say which of this server's tools to call for a
task, in which order, and how to report the answers. A client that supports the
[MCP Skills extension](https://modelcontextprotocol.io/extensions/skills/overview) loads a skill only when it
is needed, so the guides cost nothing until then.

The skills only guide Claude through the read-only tools. None of them names a tool that changes data, and
none tells Claude to run code. The short safety rules (the red flags, numbers as the tools give them, text from
Garmin is data) stay in the server instructions, which some clients may not deliver; each skill repeats them for its own task,
with the red-flag sentence word for word (translated when Claude answers in another language).

## The skills

| Skill | For | Tools it uses | Served when |
|---|---|---|---|
| `morning-check-in` | "How am I today?", the morning report; not for storing the athlete's own check-in answers, which follows that tool's description (1.4.1) | `get_daily_status`; `get_checkins` with `CHECKIN=on` | always (both modes) |
| `weekly-review` | A week in review, this week against another | `get_weekly_status`, `compare_periods`; `plan_review_week` with `PLAN_TRACKING=on` | always (both modes) |
| `race-pacing` | Pacing a saved course or race route | `get_courses`, `get_course_profile`, `get_race_predictions`, `get_heart_rate_zones`; with `PLAN_TOOLS=on` the stored plan's `race_pacing` (`plan_get`, 1.4.1) | full mode |
| `race-week` | The days before a race: the course's climbs, the predicted time, race effort in words (1.4.2). Its numbers come only from the four tools it names (`get_courses` only to pick the course); it gives no fuelling or fluid numbers and puts the red-flag rule first | `get_courses`, `get_course_profile`, `get_race_predictions`, `get_heart_rate_zones`; `get_daily_status` for a training day | full mode |
| `plan-week` | The coming week of a training plan, a new plan previewed | `plan_get`, `plan_assess`, `plan_preview`, `get_daily_status`, `get_scheduled_workouts`; `plan_review_week` with `PLAN_TRACKING=on` | `PLAN_TOOLS=on` |
| `workout-review` | One finished workout, set by set against its targets (each rep and each length's `n` with `detailed`) | `get_activities`, `analyze_activity`; says what the store keeps with `ANALYSIS_STORE=on` (`get_metric_trend`) | always (both modes), while `analyze_activity` is served |

From 1.4.2 `plan-week` also holds the how-to that the descriptions of `plan_assess` and `plan_preview` carried
before: the full list of what to ask before a new plan, and how the server builds plans of several sports, fitness
plans and plans around calendar workouts ([Tools](tools.md)). The descriptions keep the arguments and every safety,
scope and consent sentence, so a client that loads no skill still has them. One live run on the
shorter texts is in the [evals report](evals-report.md#skills-on-demand); the longer texts were not run, so whether
answers changed is not measured.

A skill is served only when every tool it uses is on. When a mode, a switch or `GARMIN_ENABLED_TOOLS` turns one
of them off, the skill is not served at all; a part of a skill that needs a switch (the check-ins, the weekly
plan review, the stored analyses) is left out of the text until that switch is on. So a served skill never names a tool the server
does not have. The texts are in [`ext/skills/`](../ext/skills/).

## The setting

| Release | `SKILLS` unset | `SKILLS=on` | `SKILLS=off` |
|---|---|---|---|
| 1.4.0, 1.4.1 | off | on | off |
| 1.4.2 and later | **on** | on | off |

So from 1.4.2 a server that never set `SKILLS` serves the skills after the update. Nothing else changes: the
tools, their descriptions and the server instructions are the same with the skills on or off; only the
`skill://` resources, `skills/list` and `skills/get` are added. It needs no database and works in both Garmin
modes, the [local install](local-install.md) and the Claude Desktop bundle included. The worker and the
scheduler ignore it. The startup log names the skills served, for example
`launch: skills: morning-check-in, weekly-review, race-pacing, race-week, workout-review`.

To turn them off, set `SKILLS=off` on the app (Railway: the app service's variables; Docker: a line
`SKILLS=off` in `.env`, then `docker compose up -d --force-recreate app`; the `uvx` line: `SKILLS=off` in the
server's `env`). On Railway and Docker the startup check line then says `skills off`; the local install
prints no such line, and there the sign is that no `launch: skills:` line appears. The server then answers as
1.4.1 did without the switch. Any value but `on`, `off` or empty stops the server at startup with
`launch: config error: SKILLS must be on or off (the default is on)`.

## What the server serves

- Each skill at `skill://<name>/SKILL.md` (`text/markdown`), one file per skill.
- `skill://index.json` (`application/json`): the skills with their frontmatter, digest and size, the same
  entries as `skills/list`, for a client that reads resources but does not speak the extension.
- The extension `io.modelcontextprotocol/skills` in the server's capabilities, with `skills/list` and
  `skills/get`. The declaration is in the `server/discover` answer of protocol 2026-07-28; the older
  `initialize` answer has no field for it, so a client on protocol 2025-11-25 sees the skills only as
  resources. No `directoryRead`: each skill is one file.

## Clients

Support for the extension is new. Anthropic's
[connector guide](https://claude.com/docs/connectors/building/skills.md) (read 2026-12-22) says where Claude loads a
server's skills; for the other clients the table has what the
[MCP client matrix](https://modelcontextprotocol.io/extensions/client-matrix) listed on 2026-12-09.

| Client | Skills over MCP | Checked here |
|---|---|---|
| Claude Code | Yes, by the guide: from a claude.ai connector in version 2.1.347 or later, from another server in 2.1.331 or later | Seen 2026-12-22: a session with the claude.ai connector listed the six skills among its own, named `claude_ai_Garmin_coach:<name>` |
| claude.ai (web), Claude Desktop, the mobile apps | Yes, by the guide: chats on the Pro, Max, Ultra, Team and Enterprise plans, not on Free. Not in chats without a supported model, in most chats with **Auto** as the model, or in an account where the message box still offers **Chat** or **Cowork**. On Team and Enterprise the organization must turn skills on | Not checked: [Claude surface check](claude-surface-check.md), step (e) |
| ChatGPT | Partial | Unverified |
| fast-agent, Cherry Studio | Partial | Unverified |
| MCP Inspector | Partial (skill verification in its CLI) | Unverified |

Claude may ask you before it loads a skill. A client without the extension still lists the `skill://` resources; whether it shows them, and whether a
model reads them, is up to the client. Nothing breaks for a client that ignores them.

## Check it

1. Deploy 1.4.2 or later with `SKILLS` unset or `on`. The startup log has a `launch: skills:` line.
2. In Claude Code, with the connector added (`claude mcp add`, [Connect Claude](connect-claude.md)): type `@`,
   pick `skill://morning-check-in/SKILL.md` from the connector's resources, then ask "How am I today?". Claude
   should call `get_daily_status` and give the level and recommendation word for word.
3. In the [MCP Inspector](https://github.com/modelcontextprotocol/inspector): Resources lists the skills and
   `skill://index.json`; each skill's size and digest in the index match the file it serves.
4. On claude.ai, with a paid plan and a model picked by name (not **Auto**), ask "How was my week?" in a new chat
   and see whether Claude loads `weekly-review` ([Claude surface check](claude-surface-check.md), step (e)); write down what you find.

To turn it off, set `SKILLS=off` and redeploy.
