"""owner_auth's OAuth provider: the loopback-aware client model, the refresh replay window,
OwnerAuthProvider and the OwnerAuth bundle build() returns."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable, List, Optional

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
)
from mcp.server.auth.settings import AuthSettings
from mcp.shared.auth import InvalidRedirectUriError, OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl, PrivateAttr, ValidationError

import auth_config
import auth_store
from auth_config import AuthConfig
from auth_store import AuthStore, hash_secret

from owner_auth.base import (
    REDIRECT_HELP,
    REDIRECT_NO_LONGER_ALLOWED,
    REGISTRATION_BUCKET,
    REPLAY_MAX_ENTRIES,
    STATIC_CLIENT_ID,
    SUBJECT,
    _S256_CHALLENGE,
    _canonical,
    _exact_redirects,
    _host_of,
    _is_loopback,
    _loopback_key,
    _normal,
    _plan_writes_on,
    _same_secret,
    _shown_name,
    _split,
    log,
)


# --- clients --------------------------------------------------------------------------


class LoopbackAwareClient(OAuthClientInformationFull):  # type: ignore[misc]  # the SDK's model (Any here)
    """What get_client() returns. The SDK calls these two methods itself at
    /authorize (handlers/authorize.py), so no SDK patch is needed.

    get_client() also hands it the provider's redirect_allowed(): a URI the
    client registered while ALLOWED_REDIRECT_URIS listed it is refused once the
    entry is gone, the same way as a URI it never registered (a 400, no redirect)."""

    _redirect_allowed: Optional[Callable[[AnyUrl], bool]] = PrivateAttr(default=None)

    def validate_redirect_uri(self, redirect_uri: Optional[AnyUrl]) -> AnyUrl:
        chosen = self._registered_redirect(redirect_uri)
        if self._redirect_allowed is not None and not self._redirect_allowed(chosen):
            raise InvalidRedirectUriError(REDIRECT_NO_LONGER_ALLOWED)
        return chosen

    def _registered_redirect(self, redirect_uri: Optional[AnyUrl]) -> AnyUrl:
        # RFC 8252 section 7.3: a native client (Claude Code) picks its port at run
        # time, so a registered loopback URI matches on any port. The code is bound
        # to the URI actually requested, and /token compares against that string.
        if redirect_uri is not None and _is_loopback(redirect_uri):
            wanted = _loopback_key(redirect_uri)
            for registered in self.redirect_uris or []:
                if _is_loopback(registered) and _loopback_key(registered) == wanted:
                    return redirect_uri
        # Any other URI must match a registered one exactly, compared in the same
        # spelling (an empty path is "/", as for loopback), so an
        # ALLOWED_REDIRECT_URIS entry like "https://app.example.com" works too.
        if redirect_uri is not None:
            spelled = _normal(redirect_uri)
            for registered in self.redirect_uris or []:
                if spelled is not None and _normal(registered) == spelled:
                    return redirect_uri
        return super().validate_redirect_uri(redirect_uri)

    def validate_scope(self, requested_scope: Optional[str]) -> Optional[List[str]]:
        # One owner, one all-or-nothing grant: scopes mean nothing here, and
        # claude.ai has been seen asking for "claudeai". Accept and echo.
        if requested_scope is None:
            return None
        return [s for s in requested_scope.split(" ") if s]


# --- the provider -----------------------------------------------------------------------


@dataclass(frozen=True)
class _Replay:
    """What a refresh rotation returned, kept in memory only for REFRESH_REUSE_GRACE."""

    token: OAuthToken
    access_expires_at: float
    client_id: str
    rotated_at: float
    refresh_hash: str


class OwnerAuthProvider:
    """OAuthAuthorizationServerProvider for one owner (SDK/server/auth/provider.py:146;
    structural typing, no subclassing). Records live in AuthStore."""

    def __init__(
        self, config: AuthConfig, store: AuthStore, writes_offered: Optional[Callable[[], bool]] = None
    ) -> None:
        self.config = config
        self.store = store
        # Whether the consent page offers plan:write: PLAN_WRITES as feature_config reads
        # it from the environment (on only with its prerequisites), read on every page.
        self.writes_offered: Callable[[], bool] = writes_offered or _plan_writes_on
        self._allowed_redirects = _exact_redirects(config)
        # Guards refresh rotation together with the replay map; the
        # store has its own lock per operation. Nothing awaits while holding it.
        self._lock = threading.Lock()
        self._replay: "OrderedDict[str, _Replay]" = OrderedDict()
        self._binding_key: Optional[bytes] = None

    def browser_binding(self, pending_id: str) -> str:
        """The consent cookie's value for one pending id: HMAC-SHA256 under the store's own random key."""
        if self._binding_key is None:
            self._binding_key = self.store.consent_binding_key()
        return hmac.new(self._binding_key, pending_id.encode("utf-8"), hashlib.sha256).hexdigest()

    @property
    def clock(self) -> Callable[[], float]:
        return self.store.clock

    def _revoke(self, grant_id: str, reason: str) -> None:
        client_id = self.store.revoke_grant(grant_id, reason)
        if client_id is not None:
            log.warning("token: grant revoked for client %s (%s)", client_id, reason)

    # registration

    def redirect_allowed(self, uri: AnyUrl) -> bool:
        """Exact https allowlist, or http loopback on any port and path; never a
        fragment or user info."""
        if uri.fragment is not None or uri.username or uri.password:
            return False
        if _is_loopback(uri):
            return True
        try:
            return str(AnyUrl(str(uri))) in self._allowed_redirects
        except ValidationError:
            return False

    async def get_client(self, client_id: str) -> Optional[OAuthClientInformationFull]:
        info = self.store.get_client(client_id)
        if info is None:
            return None
        try:
            client = LoopbackAwareClient.model_validate_json(info)
        except ValidationError:
            # Never let the error (it quotes the record, client secret included) reach a log.
            return None
        client._redirect_allowed = self.redirect_allowed  # today's allowlist, not the one at registration
        return client

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        uris = client_info.redirect_uris or []
        if not uris or not all(self.redirect_allowed(u) for u in uris):
            raise RegistrationError("invalid_redirect_uri", REDIRECT_HELP)
        if not set(client_info.grant_types or []) <= set(auth_config.GRANT_TYPES):
            raise RegistrationError("invalid_client_metadata", "grant_types: only authorization_code and refresh_token")
        try:
            evicted = self.store.add_client(
                client_info.client_id,
                client_info.model_dump_json(),
                max_clients=auth_config.MAX_CLIENTS,
                evict_idle_days=auth_config.EVICT_IDLE_DAYS,
                pending_ttl=auth_config.PENDING_TTL,
                bucket=REGISTRATION_BUCKET.get(),
            )
        except auth_store.ClientLimitError:
            log.warning(
                "dcr: registration refused: every registered client holds a sign-in used in the last %g days",
                auth_config.EVICT_IDLE_DAYS,
            )
            raise RegistrationError("invalid_client_metadata", "too many registered clients; try again later") from None
        for gone in evicted:
            for _ in gone["revoked_grants"]:
                log.warning("token: grant revoked for client %s (%s)", gone["client_id"], auth_store.REASON_EVICTED)
            if gone["in_flight"]:
                log.warning(
                    "dcr: evicted client %s, a sign-in in progress of the caller holding the most in the "
                    "full client table",
                    gone["client_id"],
                )
            else:
                log.info("dcr: evicted idle client %s", gone["client_id"])
        stored, _ = self.store.counts()
        log.info(
            "dcr: registered client %s (%s), auth method %s, %d clients stored",
            client_info.client_id,
            _shown_name(client_info.client_name),
            client_info.token_endpoint_auth_method,
            stored,
        )

    # authorization

    def _bind_resource(self, requested: Optional[str]) -> str:
        if requested is None:
            return self.config.resource_url  # clients SHOULD send it; bind to us anyway
        canonical = _canonical(requested)
        if canonical is None or canonical != _canonical(self.config.resource_url):
            raise AuthorizeError("invalid_target", "unknown resource")
        return self.config.resource_url

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        resource = self._bind_resource(params.resource)
        if not _S256_CHALLENGE.fullmatch(params.code_challenge or ""):
            raise AuthorizeError("invalid_request", "code_challenge must be a 43-character S256 value")
        scopes = " ".join(params.scopes or [])
        if (params.state is not None and len(params.state) > auth_config.MAX_STATE_LEN) or len(
            scopes
        ) > auth_config.MAX_SCOPE_LEN:
            raise AuthorizeError("invalid_request", "state or scope too long")
        pending = secrets.token_urlsafe(32)
        try:
            stored = self._add_pending(client, params, pending, scopes, resource)
        except auth_store.RequestOpenedError:
            # The first browser that opened this link holds its consent cookie; a copy forwarded to
            # another browser (security review X1) gets an error at Claude, not a second consent page.
            log.warning("authorize: refused, client %s opened this sign-in link before", client.client_id)
            raise AuthorizeError("invalid_request", "this sign-in link was already opened; start again") from None
        if not stored:  # never delete another client's sign-in to make room
            raise AuthorizeError("temporarily_unavailable", "too many sign-ins in progress; try again in a few minutes")
        log.info("authorize: client %s, redirect host %s", client.client_id, _host_of(str(params.redirect_uri)))
        return f"{self.config.consent_url}?req={pending}"

    def _add_pending(
        self, client: OAuthClientInformationFull, params: AuthorizationParams, pending: str, scopes: str, resource: str
    ) -> bool:
        return self.store.add_pending(
            pending_hash=hash_secret(pending),
            client_id=client.client_id,
            redirect_uri=str(params.redirect_uri),
            redirect_uri_explicit=params.redirect_uri_provided_explicitly,
            state=params.state,
            code_challenge=params.code_challenge,
            scopes=scopes,
            resource=resource,
            ttl=auth_config.PENDING_TTL,
            max_pending=auth_config.MAX_PENDING,
            max_per_client=auth_config.MAX_PENDING_PER_CLIENT,
        )

    # codes

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> Optional[AuthorizationCode]:
        row = self.store.get_code(hash_secret(authorization_code))
        if row is None or row["client_id"] != client.client_id:
            return None
        if row["used_at"] is not None:
            # RFC 6749 section 4.1.2: a code used twice; revoke what it produced.
            if row["grant_id"]:
                self._revoke(row["grant_id"], auth_store.REASON_CODE_REUSE)
            return None
        return AuthorizationCode(
            code=authorization_code,
            scopes=_split(row["scopes"]),
            expires_at=row["expires_at"],  # the SDK checks expiry; exchange checks it again
            client_id=row["client_id"],
            code_challenge=row["code_challenge"],
            redirect_uri=AnyUrl(row["redirect_uri"]),
            redirect_uri_provided_explicitly=bool(row["redirect_uri_explicit"]),
            resource=row["resource"],
            subject=SUBJECT,
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        access, refresh = "at_" + secrets.token_urlsafe(32), "rt_" + secrets.token_urlsafe(32)
        result = self.store.exchange_code(
            code_hash=hash_secret(authorization_code.code),
            client_id=client.client_id,
            grant_id=secrets.token_hex(16),
            access_hash=hash_secret(access),
            refresh_hash=hash_secret(refresh),
            access_ttl=auth_config.ACCESS_TTL,
            refresh_ttl=auth_config.REFRESH_TTL,
        )
        if not result["ok"]:
            if result["revoked"]:  # lost a race with another exchange of the same code
                log.warning(
                    "token: grant revoked for client %s (%s)", result["revoked"][1], auth_store.REASON_CODE_REUSE
                )
            if result["reason"] == "expired":
                raise TokenError("invalid_grant", "authorization code has expired")
            raise TokenError("invalid_grant", "authorization code already used")
        log.info(
            "token: code exchanged for client %s (auth method %s)", client.client_id, client.token_endpoint_auth_method
        )
        return OAuthToken(
            access_token=access,
            token_type="Bearer",
            expires_in=auth_config.ACCESS_TTL,
            scope=result["scopes"] or None,
            refresh_token=refresh,
        )

    # refresh tokens: rotation with an idempotent replay window

    def _replay_prune(self, now: float) -> None:
        while self._replay:
            oldest = next(iter(self._replay.values()))
            if now - oldest.rotated_at <= auth_config.REFRESH_REUSE_GRACE:
                break
            self._replay.popitem(last=False)

    def _replay_for(self, token_hash: str, client_id: str) -> Optional[_Replay]:
        """The pair a rotation of this token returned, if a retry may get it again:
        at most REFRESH_REUSE_GRACE old, the same client, the new refresh token still
        unused and its grant not revoked. Call with self._lock held."""
        now = self.clock()
        self._replay_prune(now)
        entry = self._replay.get(token_hash)
        if entry is None or entry.client_id != client_id:
            return None
        if now - entry.rotated_at > auth_config.REFRESH_REUSE_GRACE:
            return None
        if not self.store.refresh_unused(entry.refresh_hash):
            return None
        return entry

    def _replay_put(self, token_hash: str, entry: _Replay) -> None:
        self._replay_prune(entry.rotated_at)
        self._replay[token_hash] = entry
        self._replay.move_to_end(token_hash)
        while len(self._replay) > REPLAY_MAX_ENTRIES:
            self._replay.popitem(last=False)

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> Optional[RefreshToken]:
        token_hash = hash_secret(refresh_token)
        with self._lock:
            row = self.store.get_token(token_hash, "refresh")
            if row is None or row["client_id"] != client.client_id:
                return None
            if row["revoked_at"] is not None or row["expires_at"] <= self.clock():
                return None
            if row["used_at"] is not None and self._replay_for(token_hash, client.client_id) is None:
                # A rotated-away refresh token came back: a copy exists somewhere.
                self._revoke(row["grant_id"], auth_store.REASON_REFRESH_REUSE)
                return None
        return RefreshToken(
            token=refresh_token,
            client_id=row["client_id"],
            scopes=_split(row["scopes"]),
            expires_at=int(row["expires_at"]),
            resource=row["resource"],
            subject=SUBJECT,
        )

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: List[str]
    ) -> OAuthToken:
        old_hash = hash_secret(refresh_token.token)
        access, refresh = "at_" + secrets.token_urlsafe(32), "rt_" + secrets.token_urlsafe(32)
        access_scopes = " ".join(scopes)
        # The rotation, its inserts and the map entry happen together,
        # with no await, so a concurrent duplicate sees an unused token or the entry.
        with self._lock:
            rotated = self.store.rotate_refresh(
                old_hash=old_hash,
                client_id=client.client_id,
                access_hash=hash_secret(access),
                refresh_hash=hash_secret(refresh),
                access_scopes=access_scopes,
                access_ttl=auth_config.ACCESS_TTL,
                refresh_ttl=auth_config.REFRESH_TTL,
            )
            now = self.clock()
            if rotated is not None:
                token = OAuthToken(
                    access_token=access,
                    token_type="Bearer",
                    expires_in=auth_config.ACCESS_TTL,
                    scope=access_scopes or None,
                    refresh_token=refresh,
                )
                self._replay_put(
                    old_hash, _Replay(token, rotated["access_expires_at"], client.client_id, now, hash_secret(refresh))
                )
                replay = None
            else:
                replay = self._replay_for(old_hash, client.client_id)
                if replay is None:
                    row = self.store.get_token(old_hash, "refresh")
                    if row is not None and row["client_id"] == client.client_id and row["used_at"] is not None:
                        self._revoke(row["grant_id"], auth_store.REASON_REFRESH_REUSE)
                    raise TokenError("invalid_grant", "refresh token is no longer valid")
        if replay is None:
            log.info("token: refresh for client %s", client.client_id)
            return token
        log.warning(
            "token: refresh token reused within %ds; returned the same pair for client %s",
            int(now - replay.rotated_at),
            client.client_id,
        )
        remaining = max(int(replay.access_expires_at - now), 0)
        return replay.token.model_copy(update={"expires_in": remaining})

    # access tokens and revocation

    async def load_access_token(self, token: str) -> Optional[AccessToken]:
        static = self.config.static_bearer
        if static is not None and _same_secret(token, static):
            # The opt-in header bearer. Header only: the SDK's BearerAuthBackend
            # reads nothing but the Authorization header.
            return AccessToken(
                token=token,
                client_id=STATIC_CLIENT_ID,
                scopes=[],
                expires_at=None,
                resource=self.config.resource_url,
                subject=SUBJECT,
            )
        row = self.store.get_token(hash_secret(token), "access")
        if row is None or row["revoked_at"] is not None or row["expires_at"] <= self.clock():
            return None
        return AccessToken(
            token=token,
            client_id=row["client_id"],
            scopes=_split(row["scopes"]),
            expires_at=int(row["expires_at"]),
            resource=row["resource"] or None,
            subject=SUBJECT,
        )

    async def revoke_token(self, token: Any) -> None:
        if getattr(token, "client_id", None) == STATIC_CLIENT_ID:
            return  # the static bearer is rotated in Railway, not here
        static = self.config.static_bearer
        if static is not None and _same_secret(token.token, static):
            return
        revoked = self.store.revoke_token_grant(hash_secret(token.token), auth_store.REASON_CLIENT)
        if revoked is not None:
            log.warning("token: grant revoked for client %s (%s)", revoked[1], auth_store.REASON_CLIENT)

    async def exchange_identity_assertion(self, client: OAuthClientInformationFull, params: Any) -> OAuthToken:
        raise TokenError("unsupported_grant_type", "The JWT bearer grant is not supported by this server")


@dataclass(frozen=True)
class OwnerAuth:
    config: AuthConfig
    settings: AuthSettings
    provider: "OwnerAuthProvider"
