"""The setup page's keys, and the Personal API key it keeps sealed on the volume.

Standard library, plus `cryptography` (in the image's core packages) imported
only where a key is sealed or opened.

One master key for the page, made from the owner secret at password-hash cost:

    M = PBKDF2-HMAC-SHA256(OWNER_SECRET, salt, auth_store.SECRET_FP_ITERATIONS)
    K = HKDF-Expand(M, "coach-mcp setup v1 <purpose>")     32 bytes per purpose

The salt is 16 random bytes in the sign-in database (meta.setup_kdf_salt),
never the salt of the stored owner-secret fingerprint, so M is not that
fingerprint. PBKDF2 and not a fast hash: the sign-in database already holds a
600,000-round fingerprint of the owner secret, and a copy of the volume (the
salt plus the sealed file) must not give a cheaper way to test guesses at a
hand-picked secret. No new variable: nothing for a deploy template to generate
and nothing more for entrypoint.sh to keep from Caddy.

Purposes:

    csrf        the setup forms' CSRF token: HMAC-SHA256(K, "setup-csrf-v1" +
                the session id's hash). Keyed by a server key, so a leaked
                setup_sessions row (a hash) cannot make a token.
    garmin-key  AES-256-GCM over the Personal API key the owner typed on the
                page (key mode), stored as <AUTH_DB's folder>/setup/
                garmin-key.sealed, 0600 in a 0700 folder. The associated data
                is the purpose line; it is not bound to PUBLIC_URL, so a
                domain change keeps the key readable.

A changed OWNER_SECRET deletes the salt (auth_store.owner_secret_changed), so
M changes and the sealed key no longer opens: it is deleted at startup with
one WARNING line and the page asks for the key again.

The keys live in process memory only. Nothing here logs a key or a secret.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import datetime
import hashlib
import hmac
import json
import logging
import os
from typing import Dict, Optional, Protocol, Tuple

import auth_store
import garmin_guard

log = logging.getLogger("garmin_ext.setup")

INFO = "coach-mcp setup v1 "
PURPOSE_CSRF = "csrf"
PURPOSE_KEY = "garmin-key"
CSRF_MESSAGE = "setup-csrf-v1"
KEY_BYTES = 32
NONCE_BYTES = 12
FOLDER_NAME = "setup"
SEALED_NAME = "garmin-key.sealed"
META_NAME = "garmin-key.json"
FILE_PREFIX = "v1:"
SEALED_MAX = 8192
LIFETIMES = (30, 90, 180, 365)       # the lifetimes Garmin offers for a Personal API key, in days

LOG_UNREADABLE = ("setup: the stored Personal API key can no longer be opened (the owner secret changed, or the "
                  "file is damaged); it was deleted. Enter the key again on the setup page.")
LOG_READ_FAILED = "setup: the stored Personal API key could not be read (%s); the file was kept."


class _SaltStore(Protocol):
    def setup_kdf_salt(self) -> bytes: ...


# (salt, rounds, SHA-256 of the secret) -> M, so one start derives it once: the stored key is read before
# the sign-in is built, and the page asks again after. Process memory only, like the keys themselves.
_MASTERS: Dict[Tuple[bytes, int, bytes], bytes] = {}


def master_key(owner_secret: str, salt: bytes, iterations: Optional[int] = None) -> bytes:
    """M (see the module text). Slow on purpose."""
    rounds = auth_store.SECRET_FP_ITERATIONS if iterations is None else iterations
    secret = owner_secret.encode("utf-8", "surrogateescape")
    slot = (salt, rounds, hashlib.sha256(secret).digest())
    cached = _MASTERS.get(slot)
    if cached is None:
        _MASTERS.clear()
        cached = _MASTERS[slot] = hashlib.pbkdf2_hmac("sha256", secret, salt, rounds)
    return cached


def purpose_key(master: bytes, purpose: str) -> bytes:
    """HKDF-Expand (RFC 5869) of one block: 32 bytes for `purpose`."""
    return hmac.new(master, (INFO + purpose).encode("ascii") + b"\x01", hashlib.sha256).digest()


def _aad(purpose: str) -> bytes:
    return (INFO + purpose).encode("ascii")


class SetupKeys:
    """The page's keys for one master key."""

    def __init__(self, master: bytes) -> None:
        if len(master) != KEY_BYTES:
            raise ValueError("setup_keys: the master key must be 32 bytes")
        self._csrf = purpose_key(master, PURPOSE_CSRF)
        self._seal = purpose_key(master, PURPOSE_KEY)

    def __repr__(self) -> str:
        return "SetupKeys(<hidden>)"

    def csrf_token(self, session_hash: str) -> str:
        return hmac.new(self._csrf, (CSRF_MESSAGE + session_hash).encode("ascii", "replace"),
                        hashlib.sha256).hexdigest()

    def csrf_ok(self, session_hash: str, given: Optional[str]) -> bool:
        """Constant-time compare of a form's token with this session's."""
        if not isinstance(given, str):
            return False
        return hmac.compare_digest(self.csrf_token(session_hash).encode("ascii"),
                                   given.encode("utf-8", "surrogateescape"))

    def seal(self, plaintext: str) -> str:
        """The file text for `plaintext`: "v1:" and base64 of a fresh random nonce plus the AES-256-GCM
        ciphertext."""
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        nonce = os.urandom(NONCE_BYTES)
        sealed = AESGCM(self._seal).encrypt(nonce, plaintext.encode("utf-8"), _aad(PURPOSE_KEY))
        return FILE_PREFIX + base64.b64encode(nonce + sealed).decode("ascii")

    def unseal(self, text: str) -> Optional[str]:
        """The plaintext, or None when the key is another one or the text was changed. Never raises on bad
        data."""
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        if not text.startswith(FILE_PREFIX):
            return None
        try:
            blob = base64.b64decode(text[len(FILE_PREFIX):].strip(), validate=True)
            plain = AESGCM(self._seal).decrypt(blob[:NONCE_BYTES], blob[NONCE_BYTES:], _aad(PURPOSE_KEY))
            return bytes(plain).decode("utf-8")
        except (InvalidTag, ValueError, TypeError, binascii.Error):
            return None


def for_store(store: _SaltStore, owner_secret: str) -> SetupKeys:
    """The keys for this server: the salt from the sign-in database (made on first use). Call it after
    auth_store.owner_secret_changed(), which deletes the salt when the secret changed."""
    return SetupKeys(master_key(owner_secret, store.setup_kdf_salt()))


# --- the stored Personal API key --------------------------------------------------------------------------


def folder_for(db_path: str) -> str:
    """The setup page's folder: `setup` beside the sign-in database (/data/setup in the image)."""
    return os.path.join(os.path.dirname(os.path.abspath(db_path)), FOLDER_NAME)


def _private_folder(folder: str) -> None:
    os.makedirs(folder, mode=0o700, exist_ok=True)
    if os.path.islink(folder):
        raise OSError("the setup folder is a symbolic link")
    os.chmod(folder, 0o700)


def has_stored_key(folder: str) -> bool:
    return os.path.isfile(os.path.join(folder, SEALED_NAME))


def store_key(keys: SetupKeys, folder: str, key: str, lifetime_days: Optional[int],
              today: Optional[datetime.date] = None) -> None:
    """Seal `key` into the folder (0700; the file 0600, written whole or not at all) and note when it
    expires (not a secret: a plain JSON file beside it). OSError when the folder cannot be written."""
    _private_folder(folder)
    garmin_guard.write_private_atomic(os.path.join(folder, SEALED_NAME), keys.seal(key))
    meta_path = os.path.join(folder, META_NAME)
    if lifetime_days in LIFETIMES:
        day = (today or datetime.datetime.now(datetime.timezone.utc).date()) + datetime.timedelta(days=lifetime_days)
        garmin_guard.write_private_atomic(meta_path, json.dumps({"expires_on": day.isoformat()}))
    else:
        with contextlib.suppress(OSError):
            os.unlink(meta_path)


def delete_key(folder: str) -> None:
    for name in (SEALED_NAME, META_NAME):
        with contextlib.suppress(OSError):
            os.unlink(os.path.join(folder, name))


def load_key(keys: SetupKeys, folder: str) -> Optional[str]:
    """The stored key, or None when there is none. A file that was read but no longer opens (or is no sealed
    key file: a symlink, too large, not ASCII) is deleted, with one WARNING line (never its content). A file
    that could not be read (permissions, an I/O error) may still be good: it is kept, and the WARNING line
    names the error's class only."""
    path = os.path.join(folder, SEALED_NAME)
    try:
        if os.path.islink(path) or os.path.getsize(path) > SEALED_MAX:
            raise ValueError("not a sealed key file")
        with open(path, encoding="ascii") as handle:
            text = handle.read()
    except FileNotFoundError:
        return None
    except ValueError:              # also UnicodeDecodeError: read, and no sealed key
        text = ""
    except OSError as exc:
        log.warning(LOG_READ_FAILED, type(exc).__name__)
        return None
    key = keys.unseal(text) if text else None
    if key is None:
        delete_key(folder)
        log.warning(LOG_UNREADABLE)
    return key


def key_expires_on(folder: str) -> Optional[datetime.date]:
    """The day the stored key expires, as the owner said when storing it, or None when unknown."""
    try:
        with open(os.path.join(folder, META_NAME), encoding="ascii") as handle:
            value = json.loads(handle.read(256)).get("expires_on")
        return datetime.date.fromisoformat(value)
    except (OSError, ValueError, TypeError, AttributeError):
        return None
