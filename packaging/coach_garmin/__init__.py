"""The commands of the local install (docs/local-install.md): the server over stdio, and the Garmin login.

The wheel puts this repository's ext/ at coach_garmin/ext/, config/enabled-tools*.txt at
coach_garmin/config/ (launch.py reads ../config/ from its own folder, as in the image) and upstream's
code at garmin_mcp/. ext/'s modules import each other by their bare names, as in the image, so ext/
goes on sys.path first. `python -m coach_garmin` runs coach-garmin.

- coach-garmin: the server over stdio for Claude Desktop or Claude Code. stdio means no sign-in and no
  setup page (ext/auth_config.py): the client starts the server itself, on this computer.
- coach-garmin-login: upstream's garmin-mcp-auth, after mcp2_compat's import hook is in place (the image
  does that with a .pth file). It saves the Garmin login where the server reads it (~/.garminconnect,
  or GARMINTOKENS).

Upstream's texts name its own command and its own next step ("run garmin-mcp-auth", "Add the server to your
MCP client"). This install has neither: its login command is coach-garmin-login and its client is Claude. Both
commands write through Reworded, which swaps those phrases for this project's (REWORDING) on the way out:
coach-garmin on stderr only (stdout carries the MCP protocol and is never touched), coach-garmin-login on
stdout and stderr. vendor/ stays upstream's code, byte for byte.
"""

import importlib.util
import os
import sys
from typing import Any, MutableMapping, TextIO, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
EXT = os.path.join(HERE, "ext")
# Run from the sources instead of the wheel (a checkout, or the .mcpb folder should the host run
# __main__.py as a file): ext/ and vendor/ are then two folders up, beside packaging/.
SOURCE_ROOT = os.path.dirname(os.path.dirname(HERE))


# The bundle's setting "Keep plans, check-ins and analyses on this computer" (packaging/mcpb/manifest.json) is a
# checkbox, and Claude Desktop sends a checkbox as LOCAL_DB=true or false. true turns on the local database and
# the switches it makes useful (docs/local-database.md); the plan switches only in full mode, where the plan
# tools work. PLAN_WRITES stays off. A switch already set keeps its value.
LOCAL_SWITCHES = ("CHECKIN", "ANALYSIS_STORE")
LOCAL_PLAN_SWITCHES = ("PLAN_TOOLS", "PLAN_TRACKING", "ACTIVITY_FEEDBACK")


def local_db_checkbox(env: MutableMapping[str, str]) -> None:
    """LOCAL_DB=true: LOCAL_DB=on and the local switches; LOCAL_DB=false: LOCAL_DB=off. Any other value is left
    as it is, for the server's own check."""
    value = (env.get("LOCAL_DB") or "").strip().lower()
    if value == "false":
        env["LOCAL_DB"] = "off"
    elif value == "true":
        env["LOCAL_DB"] = "on"
        full = (env.get("GARMIN_AUTH") or "").strip().lower() == "full"
        for name in LOCAL_SWITCHES + (LOCAL_PLAN_SWITCHES if full else ()):
            if not (env.get(name) or "").strip():
                env[name] = "on"


# Upstream's phrase -> this project's, longest first so a phrase that holds the command is swapped whole.
REWORDING: Tuple[Tuple[str, str], ...] = (
    (
        "Add the server to your MCP client (e.g., Claude Desktop)",
        "Add Coach MCP for Garmin to Claude (docs/local-install.md, step 2), or restart Claude if it is there already",
    ),
    ("Pre-authenticate with Garmin Connect for MCP server use", "Log in to Garmin once for Coach MCP for Garmin"),
    ("Garmin MCP Pre-Authentication Tool", "Coach MCP for Garmin: Garmin login"),
    ("SUCCESS: You can now use the Garmin MCP server!", "SUCCESS: Coach MCP for Garmin can now read your Garmin data."),
    ("You can use the Garmin MCP server without re-authenticating.", "Coach MCP for Garmin can use them as they are."),
    ("Restart your MCP client", "Restart Claude"),
    ("garmin-mcp-auth", "coach-garmin-login"),
)


def reword(text: str) -> str:
    """text with every REWORDING phrase swapped for this project's."""
    for old, new in REWORDING:
        if old in text:
            text = text.replace(old, new)
    return text


class Reworded:
    """A text stream that rewords what is written to it (reword()) and passes everything else to the stream it
    wraps (fileno, buffer, flush, isatty...). A phrase split over two writes stays as it is: print() writes each
    of upstream's messages in one piece."""

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream

    def write(self, text: str) -> int:
        self._stream.write(reword(text) if isinstance(text, str) else text)
        return len(text)

    def writelines(self, lines: Any) -> None:
        for line in lines:
            self.write(line)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


def reword_streams(stdout: bool) -> None:
    """Wrap sys.stderr (and sys.stdout when stdout is True) in Reworded, once."""
    if not isinstance(sys.stderr, Reworded) and sys.stderr is not None:
        sys.stderr = Reworded(sys.stderr)
    if stdout and not isinstance(sys.stdout, Reworded) and sys.stdout is not None:
        sys.stdout = Reworded(sys.stdout)


def _ext_on_path() -> None:
    ext = EXT if os.path.isdir(EXT) else os.path.join(SOURCE_ROOT, "ext")
    if ext not in sys.path:
        sys.path.insert(0, ext)
    vendor = os.path.join(SOURCE_ROOT, "vendor")
    if importlib.util.find_spec("garmin_mcp") is None and os.path.isdir(vendor):
        sys.path.insert(1, vendor)


def main() -> None:
    """coach-garmin: run the server over stdio (GARMIN_MCP_TRANSPORT may still say otherwise)."""
    os.environ.setdefault("GARMIN_MCP_TRANSPORT", "stdio")
    local_db_checkbox(os.environ)
    reword_streams(stdout=False)  # stdout is the protocol
    _ext_on_path()
    import launch

    import status_common

    for line in status_common.check_report_tz(os.environ):
        # The server starts all the same: the tools that need the day say it in the chat (tool_errors).
        print(f"coach-garmin: {line}", file=sys.stderr)
    # local_install: the login error names coach-garmin-login, not the hosted server's garmin-mcp-auth.
    launch.main(local_install=True)  # type: ignore[no-untyped-call]  # launch is not in mypy.ini's strict list yet


def login_main() -> None:
    """coach-garmin-login: log in to Garmin once and save the tokens (full mode)."""
    reword_streams(stdout=True)
    _ext_on_path()
    import mcp2_compat

    mcp2_compat.register_finder()  # type: ignore[no-untyped-call]  # nor mcp2_compat
    from garmin_mcp.auth_cli import main as upstream_login

    try:
        upstream_login()
    except EOFError:  # no terminal to type in (a pipe, a task runner): not a traceback
        sys.exit("coach-garmin-login asks for your Garmin email, password and code: run it in a terminal.")
