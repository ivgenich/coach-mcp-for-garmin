# Local install

Run Coach MCP for Garmin on your own computer, for Claude Desktop and Claude Code on that computer. It
is free and takes about two minutes: no server, no domain, no owner secret. Claude starts the server
itself when it needs it and talks to it over stdio (standard input and output), so nothing listens on
the network.

It works only on that computer, and only while Claude Desktop or Claude Code runs there. To use it
from your phone or on claude.ai, deploy it instead: the [Quickstart](../README.md#quickstart).

## What you need

- Claude Desktop or Claude Code, on macOS, Windows or Linux. Every change is checked on all three:
  CI starts the server as the `uvx` line and the bundle do and calls its tools with test data, the
  local database across a restart included. A failure on any of them stops a release (Windows since 1.4.5).
- [uv](https://docs.astral.sh/uv/getting-started/installation/), the Python package manager
  (`brew install uv` on a Mac with Homebrew). You do not need Python itself: uv fetches Python 3.14
  the first time (the image's Python since 1.4.2). That needs uv 0.9.0 (October 2025) or newer, the
  first that fetches Python 3.14: check with `uv --version`, update with `uv self update` (or
  `brew upgrade uv`). A line or config that still says `--python 3.12` keeps working: 3.12 is the
  oldest Python the server runs on.
- Your [Garmin mode](garmin-login.md#choose-a-mode), `full` or `key`, and your time zone as an IANA
  name, such as `Europe/London`.
- Not an Intel Mac: the bundle and the `uvx` line cannot install on a Mac with an Intel processor,
  because cryptography 50.0.2, which the server needs, has no build for macOS on x86_64. Use the hosted
  setup there ([Quickstart](../README.md#quickstart)).

## 1. Log in to Garmin once (full mode)

In a terminal:

```sh
uvx --python 3.14 --from git+https://github.com/ivgenich/coach-mcp-for-garmin@v1.4.10 coach-garmin-login
```

It asks for your Garmin email, password and the code Garmin sends. The password is used once and
never stored. The login is saved in your home folder, in `.garminconnect` (with a copy in
`.garminconnect_base64`), and the server reads it from there. Several failed logins in a row can
rate-limit your Garmin account for hours, so check what you type.

The login is upstream garmin-mcp's, and from 1.4.2 its messages name this install's own command and
next step: `coach-garmin-login` (also for `--verify`, `--diagnose` and `--force-reauth`) and "Add
Coach MCP for Garmin to Claude", not `garmin-mcp-auth` or "your MCP client". The server's own
messages in Claude's MCP log do the same.

In `key` mode skip this step: [create a key](garmin-login.md#key-mode-create-a-key) instead.

## 2. Add it to Claude

### Claude Desktop: the bundle

1. Download `coach-mcp-for-garmin.mcpb` from the
   [latest release](https://github.com/ivgenich/coach-mcp-for-garmin/releases/latest/download/coach-mcp-for-garmin.mcpb).
2. Open it with Claude Desktop (double-click it, or drag it onto **Settings > Extensions**), and click
   **Install**.
3. Fill in the Garmin mode (`full` or `key`), your time zone and, in `key` mode only, your Garmin
   Personal API key. Claude Desktop keeps the key as a secret setting.
4. Optional: tick **Keep plans, check-ins and analyses on this computer** to keep them in one file
   on your computer ([Local database](local-database.md)). It is off unless you tick it.

The first start takes a minute or two: uv downloads Python 3.14 and the server's packages, exactly
the versions in the bundle's `uv.lock`, each checked by its hash. The server runs from the bundle's
own files: nothing is built on your computer.

To check the file first, compare its SHA-256 with `coach-mcp-for-garmin.mcpb.sha256` from the same
release (`shasum -a 256 coach-mcp-for-garmin.mcpb`), or check where it was built with the GitHub CLI:
`gh attestation verify coach-mcp-for-garmin.mcpb --repo ivgenich/coach-mcp-for-garmin`.

### Claude Code

One line (`full` mode; put your own time zone):

```sh
claude mcp add garmin-coach --scope user --env GARMIN_AUTH=full --env REPORT_TZ=Europe/London -- uvx --python 3.14 --from git+https://github.com/ivgenich/coach-mcp-for-garmin@v1.4.10 coach-garmin
```

In `key` mode use `--env GARMIN_AUTH=key --env GARMIN_PERSONAL_API_KEY=<your key>` instead. Claude
Code then keeps the key in plain text in its settings file in your home folder (`~/.claude.json`).

From 1.4.5 the command is also there under the project's own name, `coach-mcp-for-garmin`: the same server.

The same command works in Claude Desktop without the bundle: in its config file
(**Settings > Developer > Edit Config**) add

```json
{
  "mcpServers": {
    "garmin-coach": {
      "command": "uvx",
      "args": ["--python", "3.14", "--from", "git+https://github.com/ivgenich/coach-mcp-for-garmin@v1.4.10", "coach-garmin"],
      "env": {"GARMIN_AUTH": "full", "REPORT_TZ": "Europe/London"}
    }
  }
}
```

If Claude Desktop cannot find `uvx`, put its full path as `command` (`which uvx` prints it).

## 3. Try it

Ask "How am I today?" in a new chat. It works when Claude answers with a green, yellow or red level
and a recommendation for today. If it doesn't: [Troubleshooting](troubleshooting.md).

## What works locally

The read-only core: every tool of your mode ([Tools](tools.md) lists them), the daily and weekly
status, the comparison of two periods, the course profile and the activity analysis.

With the local database, also the [morning check-in](tools.md#morning-check-in), stored activity
analyses and, in `full` mode, [training plans](training-plan.md) with
[feedback](training-plan.md#feedback-per-activity), kept in one SQLite file on your computer ([Local database](local-database.md)):

- The bundle: tick **Keep plans, check-ins and analyses on this computer** in its settings
  (**Settings > Extensions**). It turns on all of them that fit your mode.
- The `uvx` line: add `LOCAL_DB=on` and the switches you want to its `env`
  ([Turn it on](local-database.md#turn-it-on)).

Without the local database these features need `DATABASE_URL`, and the server does not start with them
on and no database. [History search](history-search.md) and writing plans to the Garmin calendar need
the hosted setup.

[Skills](skills.md) need no database and are on by default from 1.4.2; `SKILLS=off` in the `uvx` line's
`env` turns them off (the bundle has no setting for them).

## Where things live

| What | Where |
|---|---|
| The Garmin login (`full` mode) | `.garminconnect` and `.garminconnect_base64` in your home folder (`GARMINTOKENS` moves them), readable by you only |
| The Personal API key (`key` mode) | Claude Desktop's extension settings, or Claude Code's settings file |
| `key` mode's access token, for 24 hours | `.config/garmin-key/token.json` in your home folder (on Windows `%USERPROFILE%\.config\garmin-key\token.json`) |
| The local database, when it is on | `.local/share/coach-mcp/coach.db` in your home folder (on Windows `%LOCALAPPDATA%\coach-mcp\coach.db`) |
| How the last Garmin calls ended (times and an error group, no Garmin data) | `.local/state/coach-mcp-for-garmin/garmin-status.json` in your home folder, readable by you only |
| Python and the packages | uv's own folders (`uv cache dir` shows the cache) |

The tokens are plain files in your home folder: anyone who can read your files can use your Garmin
account through them. [SECURITY.md](../SECURITY.md#the-local-install) says more.

## Update

First update uv (`uv self update`, or `brew upgrade uv`): from 1.4.2 the server runs on Python 3.14,
which uv fetches from version 0.9.0 on. The bundle: download the new release's
`coach-mcp-for-garmin.mcpb` and open it again. The `uvx` line: change the version after `@v` to the
new release's.

## Remove

Remove the extension in **Settings > Extensions** (or `claude mcp remove garmin-coach --scope user`),
then delete `.garminconnect`, `.garminconnect_base64`, `.config/garmin-key` and
`.local/state/coach-mcp-for-garmin` in your home folder, and the local database's file if you turned it on. In `key` mode, also delete the key in Garmin Connect.
