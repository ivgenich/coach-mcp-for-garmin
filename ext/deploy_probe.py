"""What a running service answers scripts/deploy-all.py after a deploy (1.4.5), as one JSON line:

    python /opt/garmin-ext/deploy_probe.py

    {"probe": "coach-mcp", "version": "1.4.5", "schema": [8, 8], "url": "https://..."}

version is the code that runs here. schema is the newest migration the database has and the newest this code brings,
null without history search, and [null, N] when the database did not answer or has no table yet. url is the server's
public address (PUBLIC_URL, else Railway's domain), null where there is none, as on the worker; it is the only
setting it prints. It reads only, and a failure is never explained: the service's own log does that.
"""

from __future__ import annotations

import json
import os
import re
import sys
from typing import Any, Dict, List, Mapping, Optional

import version

_ORIGIN = re.compile(r"https://[a-z0-9.-]+(:[0-9]{1,5})?", re.ASCII)


def public_url(env: Mapping[str, str]) -> Optional[str]:
    """The public https origin, or None when there is none or it is not one."""
    url = env.get("PUBLIC_URL", "").strip().lower().rstrip("/")
    if not url and env.get("RAILWAY_PUBLIC_DOMAIN", "").strip():
        url = "https://" + env["RAILWAY_PUBLIC_DOMAIN"].strip().lower()
    url = url[:-4] if url.endswith(":443") else url
    return url if _ORIGIN.fullmatch(url) else None


def schema(env: Mapping[str, str], build: Any = None) -> Optional[List[Optional[int]]]:
    """[the database's newest migration or None, this code's newest]; None without history search."""
    dsn = env.get("DATABASE_URL", "").strip()
    if env.get("HISTORY_SEARCH", "").strip().lower() != "on" or not dsn:
        return None
    import history_store

    want = history_store.migration_files()[-1][0]
    try:
        store = (build or history_store.PgHistoryStore)(dsn)
        with store.transaction() as c:
            rows = store._rows(c, f"SELECT max(version) FROM {history_store.SCHEMA}.schema_migrations")
        return [None if rows[0][0] is None else int(rows[0][0]), want]
    except Exception:  # noqa: BLE001 - "did not answer", without the driver's words
        return [None, want]


def answer(env: Mapping[str, str]) -> Dict[str, Any]:
    return {"probe": "coach-mcp", "version": version.VERSION, "schema": schema(env), "url": public_url(env)}


if __name__ == "__main__":
    import logging

    logging.disable(logging.CRITICAL)
    sys.stdout.write(json.dumps(answer(os.environ)) + "\n")
