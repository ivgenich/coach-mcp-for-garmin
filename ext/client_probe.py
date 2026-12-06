"""Surface probe: one INFO line naming each MCP client that connects (1.2.4, roadmap M-01).

Which client is on the other end decides what this server can rely on: whether the server instructions
arrive, whether a confirmation form (elicitation) can render, whether MCP Apps, skills or tasks exist there.
docs/claude-surface-check.md is the owner's manual pass on claude.ai web, iOS and Android; this line is the
server's side of it. ClientProbe is an mcp 2.x server middleware (Server.middleware, which the SDK names as
the way to observe initialize). It logs, on the logger "garmin_ext.client_probe":

    client: name=claude-ai version=0.1.0 protocol=2025-11-25 requested=2025-11-25 via=initialize
            capabilities=elicitation(form,url) extensions(io.modelcontextprotocol/ui) roots(listChanged)

(one line), for every accepted initialize handshake (via=initialize), and on the 2026-07-28 protocol, which
has no handshake and carries the client's details on every request, once per distinct line (via=envelope,
at most MAX_ENVELOPE_LINES until the process restarts).

What it logs, and nothing else: clientInfo's name and version, the negotiated and the requested protocol
version, and the NAMES of the declared capabilities with their first-level keys (elicitation form or url,
the extension identifiers, sampling, roots, tasks): never a capability's values, a header, a token, a tool
argument or any data. Each value passes a fixed character check, as telemetry's attribute allowlist does
(ext/telemetry.py): a name keeps [A-Za-z0-9._+/()-] (others become "_"), at most 64 characters; a protocol
version must be a date; a key outside its pattern reads "other"; at most MAX_KEYS keys per level. The line
goes through the root handlers like any other, so log_privacy's secret redaction applies.

An elicitation capability with no keys is how clients before 2025-11-25 declare forms: it reads
"elicitation(empty=form)". A bug here never reaches the client: the first one turns the probe off with one
WARNING. Standard library only; install() does nothing on an SDK without Server.middleware. launch.py's server
class takes ProbedServer as its first base (probed_bases()), which installs the probe when the server is built.
"""

from __future__ import annotations

import logging
import re
import threading
from typing import Any, Awaitable, Callable, Mapping, Optional

log = logging.getLogger("garmin_ext.client_probe")

MAX_LEN = 64
MAX_KEYS = 16
MAX_ENVELOPE_LINES = 64
# The first protocol version without the initialize handshake (mcp_types.version.MODERN_PROTOCOL_VERSIONS).
MODERN_SINCE = "2026-07-28"
UNKNOWN = "-"
OTHER = "other"
_NAME_DROP_RE = re.compile(r"[^A-Za-z0-9._+/()-]")
_PROTOCOL_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_KEY_RE = re.compile(r"[A-Za-z][A-Za-z0-9._/-]{0,63}")


def _plain(value: Any) -> Any:
    """A pydantic model (the SDK's Implementation, ClientCapabilities) as its wire dict; anything else as is."""
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        return dump(by_alias=True, exclude_none=True, mode="json")
    return value


def clean_name(value: Any) -> str:
    """A clientInfo name or version for the line: allowed characters only, at most MAX_LEN; UNKNOWN if none."""
    if not isinstance(value, str) or not value.strip():
        return UNKNOWN
    return _NAME_DROP_RE.sub("_", value.strip())[:MAX_LEN]


def clean_protocol(value: Any) -> str:
    return value if isinstance(value, str) and _PROTOCOL_RE.fullmatch(value) else UNKNOWN


def _key(value: Any) -> str:
    return value if isinstance(value, str) and _KEY_RE.fullmatch(value) else OTHER


def _keys(mapping: Mapping[Any, Any]) -> list[str]:
    names = sorted({_key(k) for k in mapping})
    return names[:MAX_KEYS] + (["..."] if len(names) > MAX_KEYS else [])


def capability_names(capabilities: Any) -> str:
    """The declared capabilities as names with their first-level keys, never their values:
    "elicitation(form,url) extensions(io.modelcontextprotocol/ui) roots(listChanged)"; "none" when empty."""
    capabilities = _plain(capabilities)
    if not isinstance(capabilities, Mapping) or not capabilities:
        return "none"
    parts = []
    for name in _keys(capabilities):
        value = capabilities.get(name) if name not in (OTHER, "...") else None
        if name == "elicitation" and isinstance(value, Mapping) and not value:
            parts.append("elicitation(empty=form)")
        elif isinstance(value, Mapping) and value:
            parts.append(f"{name}({','.join(_keys(value))})")
        else:
            parts.append(name)
    return " ".join(parts)


def describe(client_info: Any, protocol: Any, requested: Any, capabilities: Any, via: str) -> str:
    """The log line for one client."""
    info = _plain(client_info)
    info = info if isinstance(info, Mapping) else {}
    return (
        f"client: name={clean_name(info.get('name'))} version={clean_name(info.get('version'))} "
        f"protocol={clean_protocol(protocol)} requested={clean_protocol(requested)} via={via} "
        f"capabilities={capability_names(capabilities)}"
    )


def _modern(version: Any) -> bool:
    return clean_protocol(version) != UNKNOWN and version >= MODERN_SINCE


class ClientProbe:
    """Server middleware (mcp 2.x Server.middleware): logs the client of every accepted initialize, and each
    distinct 2026-07-28 envelope client once. Observes only; the request and its result pass unchanged."""

    def __init__(self, max_envelope_lines: int = MAX_ENVELOPE_LINES):
        self._seen: set[str] = set()
        self._max = max_envelope_lines
        self._lock = threading.Lock()
        self._off = False

    async def __call__(self, ctx: Any, call_next: Callable[[Any], Awaitable[Any]]) -> Any:
        result = await call_next(ctx)
        if not self._off:
            try:
                self.observe(ctx, result)
            except Exception as exc:  # noqa: BLE001 - the probe never breaks a request
                self._off = True
                log.warning("client probe: off after an unexpected %s", type(exc).__name__)
        return result

    def observe(self, ctx: Any, result: Any) -> Optional[str]:
        """The line logged for this request, or None."""
        if getattr(ctx, "method", None) == "initialize":
            params = getattr(ctx, "params", None)
            params = params if isinstance(params, Mapping) else {}
            negotiated = result.get("protocolVersion") if isinstance(result, Mapping) else None
            text = describe(
                params.get("clientInfo"),
                negotiated,
                params.get("protocolVersion"),
                params.get("capabilities"),
                "initialize",
            )
            log.info("%s", text)
            return text
        if getattr(ctx, "request_id", None) is None:  # a notification
            return None
        # ServerRequestContext: the era's protocol version, and the session over the request's connection.
        version = getattr(ctx, "protocol_version", None)
        session = getattr(ctx, "session", None)
        if session is None or not _modern(version):
            return None
        client_params = getattr(session, "client_params", None)
        text = describe(
            getattr(client_params, "client_info", None),
            version,
            version,
            getattr(session, "client_capabilities", None),
            "envelope",
        )
        with self._lock:
            if text in self._seen or len(self._seen) >= self._max:
                return None
            self._seen.add(text)
            last = len(self._seen) == self._max
        log.info("%s", text)
        if last:
            log.info("client: %d distinct envelope clients logged; no more until the server restarts", self._max)
        return text


class ProbedServer:
    """Mixin for an MCPServer subclass (launch.py's ReadOnlyFastMCP): install() runs once the server is built.
    List it before the server class: class S(ProbedServer, MCPServer)."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        install(self)


def probed_bases(base: type) -> tuple[type, ...]:
    """The bases of a server class built on `base` that installs the probe: (ProbedServer, base), or (base,)
    when base already has ProbedServer (launch.gate() run again builds on its own earlier class)."""
    return (base,) if issubclass(base, ProbedServer) else (ProbedServer, base)


def install(server: Any) -> bool:
    """Add a ClientProbe to an MCPServer's low-level middleware chain (innermost). False when the SDK has no
    such chain (mcp 1.x); True when it is there (added now or before)."""
    chain = getattr(getattr(server, "_lowlevel_server", None), "middleware", None)
    if not isinstance(chain, list):
        return False
    if not any(isinstance(m, ClientProbe) for m in chain):
        chain.append(ClientProbe())
    return True
