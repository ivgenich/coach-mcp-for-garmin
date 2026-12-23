"""Upstream's Garmin login at the start of the app: its state, and the check of the hooks this repository reads."""

from __future__ import annotations


def login_state() -> str:
    """Upstream's /readyz state ("pending", "ready" or "failed"), read in this process for the setup page's
    dashboard; "unknown" when upstream's pending client is not there (checked at build time: check())."""
    try:
        from garmin_mcp import courses

        return str(courses.garmin_client._client.login_state())
    except Exception:  # noqa: BLE001 - a status line, never a failure
        return "unknown"


def check() -> None:
    """Raise RuntimeError unless upstream still has the pending client whose login_state() the setup page reads
    (the Dockerfile's patch() fails the build when an upstream bump moves it)."""
    import garmin_mcp

    if not callable(getattr(getattr(garmin_mcp, "_PendingGarminClient", None), "login_state", None)):
        raise RuntimeError(
            "launch: upstream's _PendingGarminClient.login_state() is gone; the setup page's "
            "Garmin status needs a new source"
        )
