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
"""

import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
EXT = os.path.join(HERE, "ext")
# Run from the sources instead of the wheel (a checkout, or the .mcpb folder should the host run
# __main__.py as a file): ext/ and vendor/ are then two folders up, beside packaging/.
SOURCE_ROOT = os.path.dirname(os.path.dirname(HERE))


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
    _ext_on_path()
    import launch

    launch.main()  # type: ignore[no-untyped-call]  # launch is not in mypy.ini's strict list yet


def login_main() -> None:
    """coach-garmin-login: log in to Garmin once and save the tokens (full mode)."""
    _ext_on_path()
    import mcp2_compat

    mcp2_compat.register_finder()  # type: ignore[no-untyped-call]  # nor mcp2_compat
    from garmin_mcp.auth_cli import main as upstream_login

    upstream_login()
