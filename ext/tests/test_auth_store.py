"""Tests for auth_store: the sign-in records in sqlite.

    cd ext && python -m unittest discover -s tests -t tests -p "test_auth_store*.py" -v

Standard library only; runs on Python 3.10+. Files go to a temporary
directory (TMPDIR). Fake clocks start at time.time() and only move forward.
The refresh replay window lives in owner_auth, not here: see
test_owner_auth.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
import stat
import sys
import tempfile
import time
import unittest
from unittest import mock

EXT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # ext/: the modules under test
sys.path.insert(0, EXT)

import auth_config
import auth_http
import auth_store
from auth_store import AuthStore, check_writable, hash_secret

DAY = 86400.0
IS_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0

# Callers' address buckets (auth_http.eviction_key), from the documentation ranges.
OWNER = "203.0.113.9"
STRANGER = "198.51.100.66"
TEN_48S = tuple("2001:db8:%x::/48" % n for n in range(10))  # ten IPv6 /48s


class FakeClock:
    def __init__(self):
        self.now = time.time()

    def __call__(self):
        return self.now

    def advance(self, seconds):
        assert seconds >= 0, "fake clocks only move forward"
        self.now += seconds


def fresh(label="x"):
    return f"{label}_{secrets.token_urlsafe(32)}"


class StoreCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name
        self.path = os.path.join(self.dir, "auth.sqlite")
        self.clock = FakeClock()
        self.iterations = mock.patch.object(auth_store, "SECRET_FP_ITERATIONS", 1000)
        self.iterations.start()
        self.addCleanup(self.iterations.stop)

    def open(self, path=None):
        store = AuthStore(path or self.path, clock=self.clock)
        self.addCleanup(store.close)
        return store

    def sql(self, query, args=()):
        """Read the file through a second connection."""
        db = sqlite3.connect(self.path)
        try:
            return db.execute(query, args).fetchall()
        finally:
            db.close()

    def write_sql(self, query, args=()):
        db = sqlite3.connect(self.path, isolation_level=None)
        try:
            db.execute(query, args)
        finally:
            db.close()

    # Helpers that walk a sign-in through the public API.

    def add_client(self, store, client_id=None, max_clients=200, bucket=None):
        client_id = client_id or "client-" + secrets.token_hex(4)
        store.add_client(
            client_id, '{"client_id": "%s"}' % client_id, max_clients=max_clients, evict_idle_days=7, bucket=bucket
        )
        return client_id

    def add_pending(self, store, client_id, **extra):
        pending = fresh("req")
        args = dict(
            pending_hash=hash_secret(pending),
            client_id=client_id,
            redirect_uri="https://claude.ai/api/mcp/auth_callback",
            redirect_uri_explicit=True,
            state="state-1",
            code_challenge=secrets.token_urlsafe(32),
            scopes="offline_access",
            resource="https://coach.example.com/mcp",
            ttl=600,
            max_pending=500,
            max_per_client=5,
        )
        args.update(extra)
        self.assertTrue(store.add_pending(**args))
        return pending

    def sign_in(self, store, client_id):
        """A code, exchanged: returns the grant id and the token hashes."""
        pending = self.add_pending(store, client_id)
        code = fresh("ac")
        self.assertIsNotNone(store.approve_pending(hash_secret(pending), code_hash=hash_secret(code), code_ttl=300))
        grant_id = secrets.token_hex(16)
        access, refresh = hash_secret(fresh("at")), hash_secret(fresh("rt"))
        result = store.exchange_code(
            code_hash=hash_secret(code),
            client_id=client_id,
            grant_id=grant_id,
            access_hash=access,
            refresh_hash=refresh,
            access_ttl=3600,
            refresh_ttl=30 * DAY,
        )
        self.assertTrue(result["ok"])
        return {"grant_id": grant_id, "access": access, "refresh": refresh, "code": code}

    def rotate(self, store, client_id, old_hash, scopes="offline_access"):
        access, refresh = hash_secret(fresh("at")), hash_secret(fresh("rt"))
        result = store.rotate_refresh(
            old_hash=old_hash,
            client_id=client_id,
            access_hash=access,
            refresh_hash=refresh,
            access_scopes=scopes,
            access_ttl=3600,
            refresh_ttl=30 * DAY,
        )
        return result, access, refresh


class Files(StoreCase):
    def test_new_file_is_0600(self):
        self.open()
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_new_directories_are_0700(self):
        path = os.path.join(self.dir, "a", "b", "auth.sqlite")
        old = os.umask(0o022)
        try:
            self.open(path)
        finally:
            os.umask(old)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.dir, "a")).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.dir, "a", "b")).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_existing_directory_left_unchanged(self):
        volume = os.path.join(self.dir, "data")
        os.mkdir(volume)
        os.chmod(volume, 0o755)
        self.open(os.path.join(volume, "auth.sqlite"))
        self.assertEqual(stat.S_IMODE(os.stat(volume).st_mode), 0o755)

    def test_existing_file_loses_group_and_other_bits(self):
        self.open().close()
        os.chmod(self.path, 0o644)
        self.open()
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_rollback_journal_not_wal(self):
        store = self.open()
        self.add_client(store)
        self.assertEqual(self.sql("PRAGMA journal_mode")[0][0].lower(), "delete")
        self.assertEqual(sorted(os.listdir(self.dir)), ["auth.sqlite"])

    def test_wal_file_is_switched_back(self):
        db = sqlite3.connect(self.path)
        db.execute("PRAGMA journal_mode=WAL")
        db.close()
        self.open()
        self.assertEqual(self.sql("PRAGMA journal_mode")[0][0].lower(), "delete")


class Schema(StoreCase):
    def test_creates_every_table_and_version(self):
        self.open()
        tables = {r[0] for r in self.sql("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertTrue({"meta", "clients", "pending", "codes", "grants", "tokens"} <= tables)
        indexes = {r[0] for r in self.sql("SELECT name FROM sqlite_master WHERE type = 'index'")}
        self.assertTrue(
            {"tokens_by_grant", "tokens_by_parent", "codes_by_client", "pending_by_client", "grants_by_client"}
            <= indexes
        )
        self.assertEqual(self.sql("SELECT value FROM meta WHERE key = 'schema_version'"), [("1",)])

    def test_reopen_keeps_records(self):
        store = self.open()
        client_id = self.add_client(store)
        store.close()
        self.assertIsNotNone(self.open().get_client(client_id))

    def test_newer_schema_is_refused(self):
        self.open().close()
        self.write_sql("UPDATE meta SET value = '2' WHERE key = 'schema_version'")
        with self.assertRaises(auth_store.SchemaVersionError) as cm:
            AuthStore(self.path, clock=self.clock)
        self.assertEqual(cm.exception.version, "2")
        self.assertEqual(
            check_writable(self.path),
            [
                f"AUTH_DB: {self.path} has schema version 2; this server knows 1; "
                "deleting the file signs everyone out and starts fresh"
            ],
        )
        # Nothing was changed by the refusal.
        self.assertEqual(self.sql("SELECT value FROM meta WHERE key = 'schema_version'"), [("2",)])


class CheckWritable(StoreCase):
    def assertCannotOpen(self, path, exc_name):
        lines = check_writable(path)
        self.assertEqual(len(lines), 1, lines)
        self.assertTrue(lines[0].startswith(f"AUTH_DB: cannot open {path}: {exc_name}: "), lines[0])
        self.assertTrue(lines[0].endswith("; deleting the file signs everyone out and starts fresh"), lines[0])
        self.assertNotIn("\n", lines[0])

    def test_ok_creates_the_file_0600(self):
        path = os.path.join(self.dir, "new", "auth.sqlite")
        self.assertEqual(check_writable(path), [])
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(check_writable(path), [])  # an existing good file too
        # The probe write was rolled back.
        db = sqlite3.connect(path)
        try:
            self.assertEqual(db.execute("SELECT key FROM meta ORDER BY key").fetchall(), [("schema_version",)])
        finally:
            db.close()

    def test_parent_is_a_file(self):
        blocker = os.path.join(self.dir, "file")
        open(blocker, "w").close()
        self.assertCannotOpen(os.path.join(blocker, "auth.sqlite"), "NotADirectoryError")

    def test_path_is_a_directory(self):
        self.assertCannotOpen(self.dir, "IsADirectoryError")

    def test_not_a_database(self):
        with open(self.path, "wb") as f:
            f.write(b"this is not a database file" * 100)
        self.assertCannotOpen(self.path, "DatabaseError")

    @unittest.skipIf(IS_ROOT, "root ignores file modes")
    def test_unwritable_directory(self):
        locked = os.path.join(self.dir, "locked")
        os.mkdir(locked, 0o500)
        self.addCleanup(os.chmod, locked, 0o700)
        self.assertCannotOpen(os.path.join(locked, "auth.sqlite"), "PermissionError")
        self.assertCannotOpen(os.path.join(locked, "sub", "auth.sqlite"), "PermissionError")

    @unittest.skipIf(IS_ROOT, "root ignores file modes")
    def test_existing_file_in_a_directory_without_room_for_the_journal(self):
        self.assertEqual(check_writable(self.path), [])
        os.chmod(self.dir, 0o500)
        self.addCleanup(os.chmod, self.dir, 0o700)
        self.assertCannotOpen(self.path, "OperationalError")

    @unittest.skipIf(IS_ROOT, "root ignores file modes")
    def test_read_only_file(self):
        self.assertEqual(check_writable(self.path), [])
        os.chmod(self.path, 0o400)
        self.assertCannotOpen(self.path, "PermissionError")


class Basics(StoreCase):
    def test_hash_secret(self):
        self.assertEqual(hash_secret("abc"), hashlib.sha256(b"abc").hexdigest())
        self.assertEqual(len(hash_secret("\udce9 lone surrogate")), 64)

    def test_close_is_idempotent_and_final(self):
        store = self.open()
        store.close()
        store.close()
        with self.assertRaises(sqlite3.ProgrammingError):
            store.get_client("x")

    def test_counts(self):
        store = self.open()
        self.assertEqual(store.counts(), (0, 0))
        client_id = self.add_client(store)
        self.add_client(store)
        tokens = self.sign_in(store, client_id)
        self.assertEqual(store.counts(), (2, 1))
        store.revoke_grant(tokens["grant_id"], "revoked by client")
        self.assertEqual(store.counts(), (2, 0))


class SingleUse(StoreCase):
    def test_take_pending_once(self):
        store = self.open()
        pending = self.add_pending(store, self.add_client(store))
        self.assertIsNotNone(store.get_pending(hash_secret(pending)))
        row = store.take_pending(hash_secret(pending))
        self.assertEqual(row["state"], "state-1")
        self.assertIsNone(store.take_pending(hash_secret(pending)))
        self.assertIsNone(store.get_pending(hash_secret(pending)))

    def test_approve_pending_once(self):
        store = self.open()
        pending = self.add_pending(store, self.add_client(store))
        code1, code2 = fresh("ac"), fresh("ac")
        self.assertIsNotNone(store.approve_pending(hash_secret(pending), code_hash=hash_secret(code1), code_ttl=300))
        self.assertIsNone(store.approve_pending(hash_secret(pending), code_hash=hash_secret(code2), code_ttl=300))
        self.assertIsNotNone(store.get_code(hash_secret(code1)))
        self.assertIsNone(store.get_code(hash_secret(code2)))

    def test_expired_pending_cannot_be_taken(self):
        store = self.open()
        pending = self.add_pending(store, self.add_client(store))
        self.clock.advance(601)
        self.assertIsNone(store.get_pending(hash_secret(pending)))
        self.assertIsNone(store.take_pending(hash_secret(pending)))
        self.assertIsNone(store.approve_pending(hash_secret(pending), code_hash="h", code_ttl=300))
        self.assertIsNone(store.pending_failure(hash_secret(pending), max_failures=3))

    def test_code_once_and_reuse_revokes(self):
        store = self.open()
        client_id = self.add_client(store)
        tokens = self.sign_in(store, client_id)
        again = store.exchange_code(
            code_hash=hash_secret(tokens["code"]),
            client_id=client_id,
            grant_id="other",
            access_hash="a",
            refresh_hash="r",
            access_ttl=3600,
            refresh_ttl=30 * DAY,
        )
        self.assertEqual(again, {"ok": False, "reason": "used", "revoked": (tokens["grant_id"], client_id)})
        self.assertEqual(self.sql("SELECT revoked_reason FROM grants"), [("authorization code reuse",)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM grants"), [(1,)])  # no second grant
        # A third use finds it already revoked.
        third = store.exchange_code(
            code_hash=hash_secret(tokens["code"]),
            client_id=client_id,
            grant_id="x",
            access_hash="a2",
            refresh_hash="r2",
            access_ttl=3600,
            refresh_ttl=30 * DAY,
        )
        self.assertEqual(third["revoked"], None)

    def test_code_expired_or_foreign(self):
        store = self.open()
        client_id, other = self.add_client(store), self.add_client(store)
        pending = self.add_pending(store, client_id)
        code = fresh("ac")
        store.approve_pending(hash_secret(pending), code_hash=hash_secret(code), code_ttl=300)
        args = dict(
            code_hash=hash_secret(code),
            grant_id="g",
            access_hash="a",
            refresh_hash="r",
            access_ttl=3600,
            refresh_ttl=30 * DAY,
        )
        self.assertEqual(store.exchange_code(client_id=other, **args)["reason"], "missing")
        self.clock.advance(301)
        self.assertEqual(store.exchange_code(client_id=client_id, **args)["reason"], "expired")
        self.assertEqual(
            store.exchange_code(
                code_hash="nope",
                client_id=client_id,
                grant_id="g",
                access_hash="a",
                refresh_hash="r",
                access_ttl=1,
                refresh_ttl=1,
            )["reason"],
            "missing",
        )

    def test_rotate_once(self):
        store = self.open()
        client_id = self.add_client(store)
        tokens = self.sign_in(store, client_id)
        first, access2, refresh2 = self.rotate(store, client_id, tokens["refresh"])
        self.assertEqual(first["grant_id"], tokens["grant_id"])
        second, _, _ = self.rotate(store, client_id, tokens["refresh"])
        self.assertIsNone(second)
        child = store.get_token(refresh2, "refresh")
        self.assertEqual(child["parent_hash"], tokens["refresh"])
        self.assertEqual(child["scopes"], "offline_access")
        self.assertIsNone(child["used_at"])
        self.assertTrue(store.refresh_unused(refresh2))
        self.assertFalse(store.refresh_unused(tokens["refresh"]))
        self.assertIsNotNone(store.get_token(access2, "access"))
        self.assertIsNone(store.get_token(access2, "refresh"))

    def test_rotate_refused_for_other_client_expired_or_revoked(self):
        store = self.open()
        client_id, other = self.add_client(store), self.add_client(store)
        tokens = self.sign_in(store, client_id)
        self.assertIsNone(self.rotate(store, other, tokens["refresh"])[0])
        self.assertIsNone(self.rotate(store, client_id, tokens["access"])[0])  # an access token is not one
        tokens2 = self.sign_in(store, client_id)
        store.revoke_grant(tokens2["grant_id"], "revoked by client")
        self.assertIsNone(self.rotate(store, client_id, tokens2["refresh"])[0])
        self.clock.advance(30 * DAY + 1)
        self.assertIsNone(self.rotate(store, client_id, tokens["refresh"])[0])

    def test_rotation_narrows_access_scopes_only(self):
        store = self.open()
        client_id = self.add_client(store)
        tokens = self.sign_in(store, client_id)
        _, access, refresh = self.rotate(store, client_id, tokens["refresh"], scopes="")
        self.assertEqual(store.get_token(access, "access")["scopes"], "")
        self.assertEqual(store.get_token(refresh, "refresh")["scopes"], "offline_access")

    def test_revoke_once(self):
        store = self.open()
        client_id = self.add_client(store)
        tokens = self.sign_in(store, client_id)
        self.assertEqual(store.revoke_grant(tokens["grant_id"], "refresh token reuse"), client_id)
        self.assertIsNone(store.revoke_grant(tokens["grant_id"], "revoked by client"))
        self.assertEqual(self.sql("SELECT revoked_reason FROM grants"), [("refresh token reuse",)])
        self.assertIsNone(store.revoke_grant("unknown", "x"))

    def test_revoke_token_grant(self):
        store = self.open()
        client_id = self.add_client(store)
        tokens = self.sign_in(store, client_id)
        self.assertEqual(
            store.revoke_token_grant(tokens["access"], "revoked by client"), (tokens["grant_id"], client_id)
        )
        self.assertIsNone(store.revoke_token_grant(tokens["refresh"], "revoked by client"))
        self.assertIsNone(store.revoke_token_grant("unknown", "revoked by client"))
        self.assertIsNotNone(store.get_token(tokens["access"], "access")["revoked_at"])
        self.assertFalse(store.refresh_unused(tokens["refresh"]))

    def test_failures(self):
        store = self.open()
        pending = self.add_pending(store, self.add_client(store))
        h = hash_secret(pending)
        first = store.pending_failure(h, max_failures=3)
        self.assertEqual((first[0], first[2]), (1, False))
        self.assertEqual(store.pending_failure(h, max_failures=3)[0], 2)
        failures, row, deleted = store.pending_failure(h, max_failures=3)
        self.assertEqual((failures, deleted, row["state"]), (3, True, "state-1"))
        self.assertIsNone(store.get_pending(h))
        self.assertIsNone(store.pending_failure(h, max_failures=3))


class PendingCaps(StoreCase):
    def test_one_request_opens_once(self):
        # Security review X1: the same client and code challenge give one consent request, waiting or with a code.
        store = self.open()
        client_id, other = self.add_client(store), self.add_client(store)
        challenge = "k" * 43
        first = self.add_pending(store, client_id, code_challenge=challenge)
        with self.assertRaises(auth_store.RequestOpenedError):
            self.add_pending(store, client_id, code_challenge=challenge)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM pending"), [(1,)])
        self.add_pending(store, other, code_challenge=challenge)  # another client's request is its own
        self.assertIsNotNone(
            store.approve_pending(hash_secret(first), code_hash=hash_secret(fresh("ac")), code_ttl=300)
        )
        with self.assertRaises(auth_store.RequestOpenedError):  # it has a code now
            self.add_pending(store, client_id, code_challenge=challenge)
        late = "m" * 43
        self.add_pending(store, client_id, code_challenge=late, ttl=60)
        self.clock.advance(61)
        self.add_pending(store, client_id, code_challenge=late)  # an expired request without a code is gone

    def test_per_client_cap_deletes_own_oldest(self):
        store = self.open()
        client_id, other = self.add_client(store), self.add_client(store)
        theirs = self.add_pending(store, other)
        mine = []
        for _ in range(5):
            mine.append(self.add_pending(store, client_id))
            self.clock.advance(1)
        newest = self.add_pending(store, client_id)
        self.assertIsNone(store.get_pending(hash_secret(mine[0])))  # own oldest went
        for pending in mine[1:] + [newest]:
            self.assertIsNotNone(store.get_pending(hash_secret(pending)))
        self.assertIsNotNone(store.get_pending(hash_secret(theirs)))  # never another client's
        self.assertEqual(self.sql("SELECT COUNT(*) FROM pending WHERE client_id = ?", (client_id,)), [(5,)])

    def refused(self, store, client_id, **caps):
        return not store.add_pending(
            pending_hash="h",
            client_id=client_id,
            redirect_uri="https://x/cb",
            redirect_uri_explicit=True,
            state=None,
            code_challenge=secrets.token_urlsafe(32),
            scopes="",
            resource="r",
            ttl=600,
            **caps,
        )

    def test_global_cap_refuses_without_deleting(self):
        store = self.open()
        owner, stranger = self.add_client(store), self.add_client(store)
        owners = self.add_pending(store, owner, max_pending=4)
        for _ in range(3):
            self.add_pending(store, stranger, max_pending=4)
        before = self.sql("SELECT pending_hash FROM pending ORDER BY pending_hash")
        self.assertTrue(self.refused(store, stranger, max_pending=4, max_per_client=5))
        self.assertTrue(self.refused(store, owner, max_pending=4, max_per_client=5))
        self.assertEqual(self.sql("SELECT pending_hash FROM pending ORDER BY pending_hash"), before)
        self.assertIsNotNone(store.get_pending(hash_secret(owners)))

    def test_refusal_rolls_back_the_clients_own_trim(self):
        store = self.open()
        owner, stranger = self.add_client(store), self.add_client(store)
        for _ in range(2):
            self.add_pending(store, owner, max_pending=10)
        for _ in range(3):
            self.add_pending(store, stranger, max_pending=10)
        before = self.sql("SELECT pending_hash FROM pending ORDER BY pending_hash")
        # Trimming one of the stranger's 3 rows still leaves 4 live rows: refused, trim undone.
        self.assertTrue(self.refused(store, stranger, max_pending=4, max_per_client=3))
        self.assertEqual(self.sql("SELECT pending_hash FROM pending ORDER BY pending_hash"), before)

    def test_own_trim_makes_room_in_a_full_table(self):
        store = self.open()
        owner, stranger = self.add_client(store), self.add_client(store)
        owners = self.add_pending(store, owner, max_pending=4)
        for _ in range(3):
            self.add_pending(store, stranger, max_pending=4)
        # The stranger replaces its own oldest row; the owner's row stays.
        self.assertFalse(self.refused(store, stranger, max_pending=4, max_per_client=3))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM pending"), [(4,)])
        self.assertIsNotNone(store.get_pending(hash_secret(owners)))

    def test_expired_rows_do_not_count(self):
        store = self.open()
        client_id = self.add_client(store)
        for _ in range(4):
            self.add_pending(store, client_id, max_pending=4)
        self.clock.advance(601)
        self.add_pending(store, client_id, max_pending=4)

    def test_add_pending_touches_the_client(self):
        store = self.open()
        client_id = self.add_client(store)
        self.clock.advance(10)
        self.add_pending(store, client_id)
        self.assertEqual(self.sql("SELECT last_used_at FROM clients")[0][0], self.clock.now)

    def test_strangers_at_their_own_caps_leave_room_for_the_owner(self):
        # V1-3: with the real caps, every other stored client at its per-client
        # limit cannot fill the table, so no stranger can make the owner's
        # sign-in fail with "too many sign-ins in progress".
        store = self.open()
        caps = dict(max_pending=auth_config.MAX_PENDING, max_per_client=auth_config.MAX_PENDING_PER_CLIENT)
        strangers = [self.add_client(store) for _ in range(auth_config.MAX_CLIENTS - 1)]
        owner = self.add_client(store)
        rows = [
            (hash_secret(fresh("req")), client_id, self.clock.now, self.clock.now + 600)
            for client_id in strangers
            for _ in range(auth_config.MAX_PENDING_PER_CLIENT)
        ]
        db = sqlite3.connect(self.path)
        try:
            with db:
                db.executemany(
                    "INSERT INTO pending (pending_hash, client_id, redirect_uri, redirect_uri_explicit, "
                    "state, code_challenge, scopes, resource, created_at, expires_at) "
                    "VALUES (?, ?, 'https://x/cb', 1, NULL, 'c', '', 'r', ?, ?)",
                    rows,
                )
        finally:
            db.close()
        for _ in range(auth_config.MAX_PENDING_PER_CLIENT):
            self.add_pending(store, owner, **caps)
        self.add_pending(store, owner, **caps)  # past its own cap, its oldest makes room
        self.assertEqual(
            self.sql("SELECT COUNT(*) FROM pending WHERE client_id = ?", (owner,)),
            [(auth_config.MAX_PENDING_PER_CLIENT,)],
        )


class Eviction(StoreCase):
    def test_under_the_cap_nothing_is_evicted(self):
        store = self.open()
        self.add_client(store, "a", max_clients=2)
        self.assertEqual(store.add_client("b", "{}", max_clients=2, evict_idle_days=7), [])

    def test_tier1_least_recently_used_idle_client(self):
        store = self.open()
        idle_old = self.add_client(store, "idle-old")
        self.clock.advance(10)
        with_token = self.add_client(store, "with-token")
        self.sign_in(store, with_token)
        self.clock.advance(10)
        idle_new = self.add_client(store, "idle-new")
        self.clock.advance(auth_config.PENDING_TTL)  # no longer sign-ins in flight
        evicted = store.add_client("newcomer", "{}", max_clients=3, evict_idle_days=7)
        self.assertEqual(evicted, [{"client_id": idle_old, "tier": 1, "revoked_grants": [], "in_flight": False}])
        self.assertIsNone(store.get_client(idle_old))
        for kept in (with_token, idle_new, "newcomer"):
            self.assertIsNotNone(store.get_client(kept))

    def test_in_flight_and_live_clients_are_skipped(self):
        store = self.open()
        revoked_client = self.add_client(store, "revoked")
        store.revoke_grant(self.sign_in(store, revoked_client)["grant_id"], "revoked by client")
        token_client = self.add_client(store, "token")
        self.sign_in(store, token_client)
        self.clock.advance(auth_config.PENDING_TTL + 1)  # both older than a sign-in in flight
        pending_client = self.add_client(store, "pending")
        self.add_pending(store, pending_client)
        code_client = self.add_client(store, "code")
        store.approve_pending(hash_secret(self.add_pending(store, code_client)), code_hash="ch", code_ttl=300)
        self.clock.advance(5)
        evicted = store.add_client("newcomer", "{}", max_clients=4, evict_idle_days=7)
        self.assertEqual([e["client_id"] for e in evicted], ["revoked"])
        # The evicted client's rows are gone with it.
        for table in ("pending", "codes", "grants", "tokens"):
            self.assertEqual(self.sql(f"SELECT COUNT(*) FROM {table} WHERE client_id = 'revoked'"), [(0,)])

    def test_tier2_evicts_a_week_idle_client_and_revokes(self):
        store = self.open()
        old = self.add_client(store, "old")
        self.sign_in(store, old)
        self.clock.advance(3 * DAY)
        recent = self.add_client(store, "recent")
        self.sign_in(store, recent)
        self.clock.advance(4 * DAY + 60)  # "old" is idle 7 days + 1 minute, "recent" 4 days
        evicted = store.add_client("newcomer", "{}", max_clients=2, evict_idle_days=7)
        self.assertEqual(len(evicted), 1)
        self.assertEqual(
            (evicted[0]["client_id"], evicted[0]["tier"], len(evicted[0]["revoked_grants"]), evicted[0]["in_flight"]),
            ("old", 2, 1, False),
        )
        self.assertIsNone(store.get_client("old"))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM grants WHERE client_id = 'old'"), [(0,)])
        self.assertIsNotNone(store.get_client("recent"))

    def test_none_evictable_refuses_and_changes_nothing(self):
        store = self.open()
        a, b = self.add_client(store, "a"), self.add_client(store, "b")
        self.sign_in(store, a)
        self.sign_in(store, b)
        self.clock.advance(6 * DAY)  # idle, but not more than 7 days
        before = self.sql("SELECT client_id FROM clients ORDER BY client_id")
        with self.assertRaises(auth_store.ClientLimitError):
            store.add_client("newcomer", "{}", max_clients=2, evict_idle_days=7)
        self.assertEqual(self.sql("SELECT client_id FROM clients ORDER BY client_id"), before)

    def test_tier2_counts_the_newest_activity(self):
        store = self.open()
        a = self.add_client(store, "a")
        tokens = self.sign_in(store, a)
        self.clock.advance(6 * DAY)
        self.rotate(store, a, tokens["refresh"])  # grant used: activity is now
        b = self.add_client(store, "b")
        self.sign_in(store, b)
        self.clock.advance(2 * DAY)
        with self.assertRaises(auth_store.ClientLimitError):
            store.add_client("newcomer", "{}", max_clients=2, evict_idle_days=7)

    # V1-3: what needs the owner secret (a live refresh token, an unused code)
    # keeps a client out of tier 1. A consent request costs a stranger one
    # unauthenticated /authorize, so on an old client without a grant row it
    # protects nothing. A sign-in in flight (scan finding F1-01 of 1.2.4) goes
    # only after every stale registration, and then from the caller holding the
    # most of them (SignInsInFlight below).

    def test_old_clients_with_live_consent_requests_are_still_evicted(self):
        store = self.open()
        cap = auth_config.MAX_CLIENTS
        strangers = [self.add_client(store, "stranger-%03d" % n, max_clients=cap) for n in range(cap)]
        self.clock.advance(auth_config.PENDING_TTL + 1)
        for client_id in strangers:  # each re-authorized: a live consent request
            self.add_pending(store, client_id)
        evicted = store.add_client(
            "newcomer", "{}", max_clients=cap, evict_idle_days=7, pending_ttl=auth_config.PENDING_TTL
        )
        self.assertEqual(evicted, [{"client_id": "stranger-000", "tier": 1, "revoked_grants": [], "in_flight": False}])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM clients"), [(cap,)])

    def test_an_idle_owner_outlasts_every_client_without_owner_state(self):
        store = self.open()
        owner = self.add_client(store, "owner", bucket=OWNER)
        tokens = self.sign_in(store, owner)  # a refresh token: only the owner secret makes one
        self.clock.advance(8 * DAY)  # the owner has not used Claude for 8 days
        for n in range(3):  # fresh sign-ins in flight, made without the secret
            self.add_pending(store, self.add_client(store, "stranger-%d" % n, bucket=STRANGER))
            self.clock.advance(1)
        for n in range(3, 6):  # the table is full of them: the stranger's own go
            evicted = store.add_client("stranger-%d" % n, "{}", max_clients=4, evict_idle_days=7, bucket=STRANGER)
            self.assertEqual(
                evicted, [{"client_id": "stranger-%d" % (n - 3), "tier": 1, "revoked_grants": [], "in_flight": True}]
            )
            self.clock.advance(1)
        self.clock.advance(auth_config.PENDING_TTL)  # stale now: they go at tier 1, least recently used first
        for n in range(6, 9):
            evicted = store.add_client("stranger-%d" % n, "{}", max_clients=4, evict_idle_days=7, bucket=STRANGER)
            self.assertEqual(
                evicted, [{"client_id": "stranger-%d" % (n - 3), "tier": 1, "revoked_grants": [], "in_flight": False}]
            )
        self.assertIsNotNone(store.get_client(owner))
        self.assertEqual(self.sql("SELECT revoked_at FROM grants WHERE grant_id = ?", (tokens["grant_id"],)), [(None,)])

    def test_sign_ins_in_flight_go_from_the_caller_holding_the_most(self):
        store = self.open()
        for name, bucket in (("a", STRANGER), ("b", OWNER), ("c", STRANGER)):  # three in flight, oldest first
            self.add_pending(store, self.add_client(store, name, bucket=bucket))
            self.clock.advance(10)

        def register(client_id, bucket):
            self.clock.advance(1)
            return [
                e["client_id"]
                for e in store.add_client(client_id, "{}", max_clients=3, evict_idle_days=7, bucket=bucket)
            ]

        self.assertEqual(register("d", OWNER), ["a"])  # STRANGER holds two: its oldest
        self.assertEqual(register("e", STRANGER), ["b"])  # OWNER holds b and d now
        self.assertEqual(register("f", "192.0.2.1"), ["c"])  # STRANGER holds c and e
        self.assertEqual(register("g", "192.0.2.2"), ["d"])  # one each: the oldest
        for kept in ("e", "f", "g"):
            self.assertIsNotNone(store.get_client(kept))

    def test_a_consent_request_counts_as_in_flight_only_on_a_new_client(self):
        store = self.open()
        old = self.add_client(store, "old")
        self.clock.advance(auth_config.PENDING_TTL - 5)
        self.add_pending(store, old)  # re-authorized: live for ten more minutes
        self.clock.advance(5)
        recent = self.add_client(store, "recent")  # no consent request, used after "old"
        self.clock.advance(5)  # "old" is now older than PENDING_TTL
        # "old" does not count as in flight, so the least recently used goes.
        evicted = store.add_client(
            "newcomer", "{}", max_clients=2, evict_idle_days=7, pending_ttl=auth_config.PENDING_TTL
        )
        self.assertEqual([e["client_id"] for e in evicted], ["old"])
        self.assertIsNotNone(store.get_client(recent))

    def test_the_owners_old_client_reconnecting_outlasts_a_strangers(self):
        # The owner reconnects an old client after an OWNER_SECRET change (its
        # grant revoked, so nothing only the owner can create) while a stranger
        # registers. Its grant row needs the owner secret, so with its live
        # consent request it is a sign-in in flight however old it is; a
        # consent request alone would keep any old client in flight (test
        # above), so the grant row is what counts. The stranger's registrations
        # push out his own.
        store = self.open()
        owner = self.add_client(store, "owner", bucket=OWNER)
        store.revoke_grant(self.sign_in(store, owner)["grant_id"], auth_store.REASON_SECRET_CHANGED)
        self.clock.advance(DAY)
        owners = self.add_pending(store, owner)  # the consent page is open now
        for n in range(3):
            self.add_pending(store, self.add_client(store, "stranger-%d" % n, bucket=STRANGER))
            self.clock.advance(1)
        for n in range(3, 7):  # the table is full: the stranger's oldest goes
            evicted = store.add_client(
                "stranger-%d" % n,
                "{}",
                max_clients=4,
                evict_idle_days=7,
                pending_ttl=auth_config.PENDING_TTL,
                bucket=STRANGER,
            )
            self.assertEqual([e["client_id"] for e in evicted], ["stranger-%d" % (n - 3)])
            self.clock.advance(1)
        self.assertIsNotNone(store.get_pending(hash_secret(owners)))
        self.clock.advance(auth_config.PENDING_TTL)  # the strangers are stale; the owner opens the page again
        self.add_pending(store, "owner")
        for n in range(7, 10):
            evicted = store.add_client(
                "stranger-%d" % n,
                "{}",
                max_clients=4,
                evict_idle_days=7,
                pending_ttl=auth_config.PENDING_TTL,
                bucket=STRANGER,
            )
            self.assertEqual(
                evicted, [{"client_id": "stranger-%d" % (n - 3), "tier": 1, "revoked_grants": [], "in_flight": False}]
            )
        self.assertIsNotNone(store.get_client(owner))

    def test_the_only_sign_in_in_flight_goes_rather_than_the_newcomer_be_refused(self):
        # A sign-in in flight no longer refuses a registration (F1-01: a table of
        # strangers' fresh clients then refused the owner's too). Here the only
        # client without a live sign-in is the owner's reconnecting one: it goes,
        # and the working sign-in stays.
        store = self.open()
        owner = self.add_client(store, "owner")
        store.revoke_grant(self.sign_in(store, owner)["grant_id"], auth_store.REASON_SECRET_CHANGED)
        other = self.add_client(store, "other")
        other_grant = self.sign_in(store, other)["grant_id"]  # a live grant, used a day ago: not evictable
        self.clock.advance(DAY)
        self.add_pending(store, owner)
        evicted = store.add_client(
            "newcomer", "{}", max_clients=2, evict_idle_days=7, pending_ttl=auth_config.PENDING_TTL
        )
        self.assertEqual(evicted, [{"client_id": "owner", "tier": 1, "revoked_grants": [], "in_flight": True}])
        self.assertIsNotNone(store.get_client(other))
        self.assertEqual(self.sql("SELECT revoked_at FROM grants WHERE grant_id = ?", (other_grant,)), [(None,)])


class SignInsInFlight(StoreCase):
    """Scan finding F1-01 (1.2.4): strangers' registrations, all inside the rate limits, pushed the owner's new
    client out of a full table and cancelled its consent page; refusing them instead (the first fix) let the same
    registrations refuse the owner's too. Each client keeps its caller's address bucket (auth_http.eviction_key:
    an IPv4 address, an IPv6 /48, wider than the /register rate limit's /64). With no stale registration left, a
    full table evicts a sign-in in flight of the caller holding the most of them, oldest first: a stranger's
    registrations push out his own, and reaching the owner's takes about one IPv4 address or IPv6 /48 per row of
    the table."""

    def register(self, store, client_id, bucket, cap=auth_config.MAX_CLIENTS):
        return store.add_client(
            client_id,
            '{"client_id": "%s"}' % client_id,
            max_clients=cap,
            evict_idle_days=auth_config.EVICT_IDLE_DAYS,
            pending_ttl=auth_config.PENDING_TTL,
            bucket=bucket,
        )

    def test_ten_addresses_never_push_out_the_owners_sign_in_in_progress(self):
        store = self.open()
        cap = auth_config.MAX_CLIENTS
        working = self.add_client(store, "owner-working", bucket=OWNER)
        tokens = self.sign_in(store, working)  # the owner's working sign-in, unused for 8 days
        self.clock.advance(8 * DAY)
        for n in range(cap - 2):  # yesterday's registrations, never used since
            self.register(store, "old-%03d" % n, "192.0.2.%d" % n)
        self.clock.advance(DAY)
        self.register(store, "owner-new", OWNER)
        owners = self.add_pending(store, "owner-new")  # the owner's consent page is open
        evicted = []
        for n in range(400):  # 40 from each of ten /48s (20 an hour per /64 pass)
            stranger = "stranger-%d-%03d" % (n % 10, n)
            evicted += self.register(store, stranger, TEN_48S[n % 10])
            self.add_pending(store, stranger)
            self.clock.advance(1)
        self.assertIsNotNone(store.get_pending(hash_secret(owners)), "the sign-in in progress is untouched")
        self.assertIsNotNone(store.get_client(working))
        self.assertEqual(self.sql("SELECT revoked_at FROM grants WHERE grant_id = ?", (tokens["grant_id"],)), [(None,)])
        # Never refused: each registration evicted one. The stale ones first, least recently used first; then
        # the strangers' own sign-ins in flight.
        self.assertEqual(len(evicted), 400)
        self.assertEqual(
            [(e["client_id"], e["in_flight"]) for e in evicted[: cap - 2]],
            [("old-%03d" % n, False) for n in range(cap - 2)],
        )
        self.assertEqual(
            {(e["client_id"].split("-")[0], e["tier"], e["in_flight"]) for e in evicted[cap - 2 :]},
            {("stranger", 1, True)},
        )
        # The owner's next registration (a retry, a second app) is never refused either: a stranger's goes.
        evicted = self.register(store, "owner-retry", OWNER)
        self.assertEqual([(e["client_id"].split("-")[0], e["in_flight"]) for e in evicted], [("stranger", True)])
        held = dict(self.sql("SELECT bucket, COUNT(*) FROM clients GROUP BY bucket"))
        self.assertEqual(held.pop(OWNER), 2)  # new, retry
        self.assertEqual(held.pop(None), 1)  # working: its bucket was cleared an hour after it registered
        self.assertEqual((sorted(held), sum(held.values())), (sorted(TEN_48S), cap - 3))
        self.assertLessEqual(max(held.values()) - min(held.values()), 1)

    def test_the_owners_registration_never_fails_on_a_table_full_of_strangers(self):
        store = self.open()
        cap = auth_config.MAX_CLIENTS
        for n in range(cap):  # every row a stranger's sign-in in progress
            self.register(store, "stranger-%03d" % n, TEN_48S[n % 10])
            self.add_pending(store, "stranger-%03d" % n)
            self.clock.advance(1)
        self.assertEqual(
            self.register(store, "owner-new", OWNER),
            [{"client_id": "stranger-000", "tier": 1, "revoked_grants": [], "in_flight": True}],
        )

    def strangers_register(self, store, addresses, count, key=auth_http.eviction_key):
        """`count` registrations, one a second (each a sign-in in flight for PENDING_TTL), from `addresses` in turn,
        each kept with `key` of its address, as owner_auth keeps it: the client ids evicted, in order."""
        gone = []
        for n in range(count):
            self.clock.advance(1)
            gone += [
                e["client_id"] for e in self.register(store, "stranger-%03d" % n, key(addresses[n % len(addresses)]))
            ]
        return gone

    def test_pushing_out_the_owners_sign_in_takes_an_address_or_a_48_per_row(self):
        """The documented bound. With every row a sign-in in flight, the owner's (its caller holds one) goes only
        once no other caller holds two: cap - 1 IPv4 addresses or IPv6 /48s at once, each with a registration
        younger than the owner's. With one fewer it never goes."""
        cap = auth_config.MAX_CLIENTS
        for networks, kept in ((cap - 2, True), (cap - 1, False)):
            for kind, addresses in (
                ("ipv6", ["2001:db8:%x:1::1" % n for n in range(networks)]),
                ("ipv4", ["192.0.2.%d" % n for n in range(networks)]),
            ):
                with self.subTest(networks=networks, kind=kind):
                    store = self.open(os.path.join(self.dir, "auth-%s-%d.sqlite" % (kind, networks)))
                    self.register(store, "owner-new", auth_http.eviction_key(OWNER))
                    self.add_pending(store, "owner-new")
                    gone = self.strangers_register(store, addresses, cap + cap // 2)
                    self.assertEqual(store.get_client("owner-new") is not None, kept)
                    self.assertEqual(gone[0], "stranger-000" if kept else "owner-new")  # the first eviction

    def test_many_64s_of_one_network_count_as_one_caller(self):
        """Owner decision of 2026-12-06. The /register rate limit counts an IPv6 caller by its /64, so a caller
        with one /56 (256 /64s: a home or small-business prefix) has a fresh budget in each. Counted that way in
        the client table too, about 200 of them pushed out the owner's sign-in in progress; counted by its /48,
        the caller holds the most and pushes out only its own."""
        cap = auth_config.MAX_CLIENTS
        one_56 = ["2001:db8:0:ab%02x::1" % n for n in range(256)]
        for key, kept, path in (
            (auth_http.bucket_key, False, os.path.join(self.dir, "auth-64.sqlite")),
            (auth_http.eviction_key, True, self.path),
        ):
            with self.subTest(key=key.__name__):
                store = self.open(path)
                self.register(store, "owner-new", key(OWNER))
                owners = self.add_pending(store, "owner-new")  # the owner's consent page is open
                gone = self.strangers_register(store, one_56, 2 * cap, key)
                self.assertEqual(store.get_pending(hash_secret(owners)) is not None, kept)
                self.assertEqual("owner-new" not in gone, kept)
                self.assertEqual(len(gone), cap + 1)  # never refused: one eviction per registration
        held = self.sql("SELECT bucket, COUNT(*) FROM clients GROUP BY bucket ORDER BY bucket")
        self.assertEqual(held, [("2001:db8::/48", cap - 1), (OWNER, 1)])

    def test_a_stranger_inside_the_owners_48_counts_as_the_owners_caller(self):
        """The cost of the /48, as SECURITY.md says: a stranger with one /64 inside the /48 the owner's client
        registered from (another customer of the same provider) and nine /64s elsewhere, 20 registrations each,
        makes the owner's caller the one holding the most, and the owner's sign-in in progress, its oldest, goes
        first. Counted by the /64, the same registrations push out only their own."""
        cap = auth_config.MAX_CLIENTS
        owner = "2001:db8:0:1::5"
        addresses = ["2001:db8:0:99::1"] + ["2001:db8:%x:1::1" % n for n in range(1, 10)]
        for key, kept, path in (
            (auth_http.bucket_key, True, os.path.join(self.dir, "auth-64.sqlite")),
            (auth_http.eviction_key, False, self.path),
        ):
            with self.subTest(key=key.__name__):
                store = self.open(path)
                self.register(store, "owner-new", key(owner))
                self.add_pending(store, "owner-new")
                gone = self.strangers_register(store, addresses, cap, key)
                self.assertEqual(gone, ["stranger-000"] if kept else ["owner-new"])

    def test_working_sign_ins_are_never_touched(self):
        """Not even by a stranger with an address per registration: a working sign-in is not one in flight."""
        store = self.open()
        cap = 20
        owners = [self.add_client(store, "owner-%d" % n, max_clients=cap, bucket=OWNER) for n in range(3)]
        grants = [self.sign_in(store, client_id)["grant_id"] for client_id in owners]
        self.clock.advance(8 * DAY)  # idle past EVICT_IDLE_DAYS
        evicted = []
        for n in range(10 * cap):
            stranger = "stranger-%03d" % n
            evicted += self.register(store, stranger, "2001:db8:%x::/48" % n, cap=cap)
            self.add_pending(store, stranger)
            self.clock.advance(1)
        self.assertEqual(len(evicted), 10 * cap - (cap - 3))
        self.assertEqual(
            {(e["client_id"].split("-")[0], e["tier"], e["in_flight"]) for e in evicted}, {("stranger", 1, True)}
        )
        self.clock.advance(auth_config.PENDING_TTL)  # the strangers' are stale now: still not the owner's
        self.assertEqual(
            [
                (e["client_id"].split("-")[0], e["tier"], e["in_flight"])
                for e in self.register(store, "later", OWNER, cap=cap)
            ],
            [("stranger", 1, False)],
        )
        for client_id, grant_id in zip(owners, grants):
            self.assertIsNotNone(store.get_client(client_id))
            self.assertEqual(self.sql("SELECT revoked_at FROM grants WHERE grant_id = ?", (grant_id,)), [(None,)])

    def test_the_owners_old_client_reconnecting_goes_after_every_new_client(self):
        """A client that signed in before (a grant row: only the owner secret makes one) with its consent page open
        goes only after every new client in flight, as in 1.2.3, however old its registration and whoever
        registered first; and it does not count for its caller, so the owner's new client beside it is not the one
        to go either."""
        store = self.open()
        cap = 20
        owner = self.add_client(store, "owner", max_clients=cap, bucket=OWNER)
        store.revoke_grant(self.sign_in(store, owner)["grant_id"], auth_store.REASON_SECRET_CHANGED)
        self.clock.advance(DAY)
        for n in range(cap - 2):  # strangers' new clients, an address each
            self.register(store, "stranger-%03d" % n, "2001:db8:%x::/48" % n, cap=cap)
            self.clock.advance(1)
        owners = self.add_pending(store, owner)  # the owner reconnects its old client
        self.register(store, "owner-new", OWNER, cap=cap)  # and adds another app: the table is full
        gone = []
        for n in range(cap - 2, 2 * (cap - 2)):  # as many again, each from an address of its own
            self.clock.advance(1)
            gone += [e["client_id"] for e in self.register(store, "stranger-%03d" % n, "2001:db8:%x::/48" % n, cap=cap)]
        self.assertEqual(gone, ["stranger-%03d" % n for n in range(cap - 2)])
        self.assertIsNotNone(store.get_pending(hash_secret(owners)))
        self.assertIsNotNone(store.get_client("owner-new"))

    def test_a_fresh_registration_without_a_consent_request_yet_is_kept(self):
        store = self.open()
        self.add_client(store, "old")
        self.clock.advance(auth_config.PENDING_TTL + 1)
        self.register(store, "owner-new", OWNER, cap=3)  # claude.ai registers, then opens /authorize
        for n, gone in ((1, []), (2, ["old"]), (3, ["stranger-1"])):
            self.clock.advance(1)
            self.assertEqual([e["client_id"] for e in self.register(store, "stranger-%d" % n, STRANGER, cap=3)], gone)
        self.assertIsNotNone(store.get_client("owner-new"))

    def test_a_full_table_of_sign_ins_in_flight_never_reaches_tier_2(self):
        """Strangers' fresh clients must not make a week-idle working sign-in the only candidate."""
        store = self.open()
        owner = self.add_client(store, "owner", bucket=OWNER)
        tokens = self.sign_in(store, owner)
        self.clock.advance(8 * DAY)
        self.register(store, "stranger-0", STRANGER, cap=2)
        self.assertEqual(
            self.register(store, "stranger-1", STRANGER, cap=2),
            [{"client_id": "stranger-0", "tier": 1, "revoked_grants": [], "in_flight": True}],
        )
        self.assertEqual(self.sql("SELECT revoked_at FROM grants WHERE grant_id = ?", (tokens["grant_id"],)), [(None,)])
        self.clock.advance(auth_config.PENDING_TTL + 1)  # stranger-1 is stale now: tier 1 still, not the owner
        self.assertEqual([e["client_id"] for e in self.register(store, "stranger-2", STRANGER, cap=2)], ["stranger-1"])


class ClientBuckets(StoreCase):
    """The clients' bucket column: added to an older file in place (schema version 1 stays), NULL in the rows an
    older server wrote, and each such row counted as a caller of its own."""

    def columns(self):
        return [row[1] for row in self.sql("PRAGMA table_info(clients)")]

    def open_as_older_server(self):
        with mock.patch.object(auth_store, "ADDED_COLUMNS", ()):
            return self.open()

    def older_server_registers(self, client_id):
        """The INSERT of a server from before the column: it names its four columns."""
        self.write_sql(
            "INSERT INTO clients (client_id, info_json, created_at, last_used_at) VALUES (?, '{}', ?, ?)",
            (client_id, self.clock.now, self.clock.now),
        )

    def test_the_bucket_is_stored(self):
        store = self.open()
        self.add_client(store, "v6", bucket="2001:db8:1::/48")
        self.add_client(store, "none")
        self.add_client(store, "long", bucket="x" * 100)
        self.assertEqual(
            self.sql("SELECT client_id, bucket FROM clients ORDER BY client_id"),
            [("long", "x" * 64), ("none", None), ("v6", "2001:db8:1::/48")],
        )

    def test_the_purge_clears_a_bucket_an_hour_after_its_registration(self):
        """add_client reads a bucket only while its client is a new sign-in in flight (PENDING_TTL), so the caller's
        address is not kept after BUCKET_KEEP: the next purge clears it, and the eviction order is unchanged."""
        self.assertGreaterEqual(auth_store.BUCKET_KEEP, auth_config.PENDING_TTL)
        store = self.open()
        self.add_client(store, "old", bucket=STRANGER)
        self.clock.advance(auth_store.BUCKET_KEEP - 1)
        self.add_client(store, "new", bucket=OWNER)
        store.purge()
        self.assertEqual(
            self.sql("SELECT client_id, bucket FROM clients ORDER BY client_id"), [("new", OWNER), ("old", STRANGER)]
        )
        self.clock.advance(1)
        store.purge()
        self.assertEqual(
            self.sql("SELECT client_id, bucket FROM clients ORDER BY client_id"), [("new", OWNER), ("old", None)]
        )
        self.clock.advance(auth_store.BUCKET_KEEP)
        self.add_client(store, "next", bucket=OWNER)  # a write purges too (every PURGE_EVERY seconds)
        self.assertEqual(
            self.sql("SELECT client_id, bucket FROM clients ORDER BY client_id"),
            [("new", None), ("next", OWNER), ("old", None)],
        )

    def test_an_older_file_gets_the_column_and_keeps_its_rows(self):
        self.open_as_older_server().close()
        self.assertNotIn("bucket", self.columns())
        self.older_server_registers("legacy")
        store = self.open()
        self.assertIn("bucket", self.columns())
        self.assertEqual(self.sql("SELECT client_id, bucket FROM clients"), [("legacy", None)])
        self.assertEqual(self.sql("SELECT value FROM meta WHERE key = 'schema_version'"), [("1",)])
        self.assertEqual(store.get_client("legacy"), "{}")
        store.close()
        self.open().close()  # a second open finds the column and adds nothing
        self.assertEqual(self.columns().count("bucket"), 1)

    def test_an_older_server_still_opens_and_writes_the_file(self):
        self.open().close()
        with mock.patch.object(auth_store, "ADDED_COLUMNS", ()):
            self.assertEqual(check_writable(self.path), [])
        self.older_server_registers("after-a-rollback")
        self.assertEqual(self.sql("SELECT bucket FROM clients"), [(None,)])

    def test_rows_without_a_bucket_count_as_one_caller_each(self):
        """A row from before the column says nothing about who registered it. As one shared bucket, a few of them
        in flight (the owner's sign-in across the upgrade, the owner's old clients reconnecting) would go before a
        stranger's; as one caller each they rank like any caller that holds one."""
        self.open_as_older_server().close()
        for name in ("legacy-a", "legacy-b"):  # registered just before the upgrade: in flight
            self.older_server_registers(name)
            self.clock.advance(1)
        store = self.open()
        for name in ("stranger-1", "stranger-2"):
            self.add_client(store, name, max_clients=4, bucket=STRANGER)
            self.clock.advance(1)

        def register(client_id):
            self.clock.advance(1)
            return [
                e["client_id"]
                for e in store.add_client(client_id, "{}", max_clients=4, evict_idle_days=7, bucket=OWNER)
            ]

        self.assertEqual(register("owner-1"), ["stranger-1"])  # STRANGER holds two
        self.assertEqual(register("owner-2"), ["legacy-a"])  # one each: the oldest


class Purge(StoreCase):
    def test_purge_rules(self):
        store = self.open()
        client_id = self.add_client(store)
        live = self.sign_in(store, client_id)  # stays: its refresh token is valid for 30 days
        revoked = self.sign_in(store, client_id)
        store.revoke_grant(revoked["grant_id"], "revoked by client")
        pending = self.add_pending(store, client_id)
        self.clock.advance(601)
        store.purge()
        self.assertEqual(self.sql("SELECT COUNT(*) FROM pending"), [(0,)])  # past expiry
        self.assertEqual(self.sql("SELECT COUNT(*) FROM codes"), [(2,)])  # not yet 1 h past
        self.assertIsNone(store.get_pending(hash_secret(pending)))
        self.clock.advance(3600)  # codes 1 h past expiry; access tokens just expired
        store.purge()
        self.assertEqual(self.sql("SELECT COUNT(*) FROM codes"), [(0,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM tokens WHERE kind = 'access'"), [(2,)])
        self.clock.advance(3600)  # access tokens 1 h past expiry
        store.purge()
        self.assertEqual(self.sql("SELECT COUNT(*) FROM tokens WHERE kind = 'access'"), [(0,)])
        self.clock.advance(30 * DAY)  # refresh tokens expired; the revoked grant is 30 days old
        store.purge()
        self.assertEqual(self.sql("SELECT COUNT(*) FROM tokens"), [(0,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM grants"), [(0,)])
        self.assertIsNotNone(store.get_client(client_id))  # clients are only evicted, never purged
        self.assertTrue(live)

    def test_revoked_grant_kept_for_30_days(self):
        store = self.open()
        client_id = self.add_client(store)
        tokens = self.sign_in(store, client_id)
        store.revoke_grant(tokens["grant_id"], "refresh token reuse")
        self.clock.advance(29 * DAY)
        store.purge()
        self.assertEqual(self.sql("SELECT COUNT(*) FROM grants"), [(1,)])
        self.clock.advance(DAY)
        store.purge()
        self.assertEqual(self.sql("SELECT COUNT(*) FROM grants"), [(0,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM tokens"), [(0,)])

    def test_grant_without_tokens_goes_after_a_day(self):
        store = self.open()
        client_id = self.add_client(store)
        tokens = self.sign_in(store, client_id)
        self.write_sql("DELETE FROM tokens WHERE grant_id = ?", (tokens["grant_id"],))
        self.clock.advance(DAY - 10)
        store.purge()
        self.assertEqual(self.sql("SELECT COUNT(*) FROM grants"), [(1,)])
        self.clock.advance(10)
        store.purge()
        self.assertEqual(self.sql("SELECT COUNT(*) FROM grants"), [(0,)])

    def test_purge_runs_at_open_and_every_ten_minutes_of_writes(self):
        store = self.open()
        client_id = self.add_client(store)
        self.add_pending(store, client_id, ttl=1)
        store.close()
        self.clock.advance(2)
        store = self.open()  # at open
        self.assertEqual(self.sql("SELECT COUNT(*) FROM pending"), [(0,)])
        self.add_pending(store, client_id, ttl=1)
        self.clock.advance(598)
        store.delete_setup_sessions()  # a write 598 s after the last purge: no purge
        self.assertEqual(self.sql("SELECT COUNT(*) FROM pending"), [(1,)])
        self.clock.advance(2)
        store.delete_setup_sessions()  # 600 s: purge
        self.assertEqual(self.sql("SELECT COUNT(*) FROM pending"), [(0,)])


class WriteConsent(StoreCase):
    """plan:write counts only with the owner's recorded consent (the ticked box), never from a scopes column."""

    def grant(self, store, client_id, *, scopes, consent):
        pending = self.add_pending(store, client_id, scopes=scopes)
        code = fresh("ac")
        store.approve_pending(
            hash_secret(pending), code_hash=hash_secret(code), code_ttl=300, scopes=scopes, write_consent=consent
        )
        before = store.get_code(hash_secret(code))["scopes"]
        access, refresh = hash_secret(fresh("at")), hash_secret(fresh("rt"))
        result = store.exchange_code(
            code_hash=hash_secret(code),
            client_id=client_id,
            grant_id=secrets.token_hex(16),
            access_hash=access,
            refresh_hash=refresh,
            access_ttl=3600,
            refresh_ttl=30 * DAY,
        )
        return before, result, access, refresh

    def test_a_ticked_grant_keeps_plan_write_through_refresh(self):
        store = self.open()
        client_id = self.add_client(store)
        code_scopes, result, access, refresh = self.grant(
            store, client_id, scopes="offline_access plan:write", consent=True
        )
        self.assertEqual((code_scopes, result["scopes"]), ("offline_access plan:write",) * 2)
        self.assertEqual(store.get_token(access, "access")["scopes"], "offline_access plan:write")
        rotated, new_access, new_refresh = self.rotate(store, client_id, refresh, scopes="offline_access plan:write")
        self.assertEqual(rotated["refresh_scopes"], "offline_access plan:write")
        self.assertEqual(store.get_token(new_access, "access")["scopes"], "offline_access plan:write")
        self.assertEqual(store.get_token(new_refresh, "refresh")["scopes"], "offline_access plan:write")

    def test_an_older_grant_with_a_requested_plan_write_never_writes(self):
        # The read-only page copied requested scopes onto codes: plan:write in the columns, no consent row.
        store = self.open()
        client_id = self.add_client(store)
        code_scopes, result, access, refresh = self.grant(
            store, client_id, scopes="offline_access plan:write", consent=False
        )
        self.assertEqual((code_scopes, result["scopes"]), ("offline_access",) * 2)
        self.assertEqual(store.get_token(access, "access")["scopes"], "offline_access")
        rotated, new_access, _ = self.rotate(store, client_id, refresh, scopes="offline_access plan:write")
        self.assertEqual(rotated["refresh_scopes"], "offline_access")
        # Even a token row that carries plan:write (written by an older server) reads without it.
        self.write_sql("UPDATE tokens SET scopes = 'offline_access plan:write'")
        self.assertEqual(store.get_token(new_access, "access")["scopes"], "offline_access")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM write_consent")[0][0], 0)

    def test_consent_rows_go_with_their_code_or_grant(self):
        store = self.open()
        client_id = self.add_client(store)
        self.grant(store, client_id, scopes="plan:write", consent=True)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM write_consent")[0][0], 2)
        self.write_sql("DELETE FROM codes")
        self.write_sql("DELETE FROM grants")
        store.purge()
        self.assertEqual(self.sql("SELECT COUNT(*) FROM write_consent")[0][0], 0)

    def test_the_scope_name_is_plan_confirms(self):
        import plan_confirm

        self.assertEqual(auth_store.WRITE_SCOPE, plan_confirm.WRITE_SCOPE)


class OwnerSecretFingerprint(StoreCase):
    def test_absent_equal_changed(self):
        secret = "TEST-ONLY-" + secrets.token_urlsafe(24)
        store = self.open()
        self.assertFalse(store.owner_secret_changed(secret))  # absent: stored
        fp = self.sql("SELECT value FROM meta WHERE key = 'owner_secret_fp'")[0][0]
        algorithm, iterations, salt, digest = fp.split("$")
        self.assertEqual((algorithm, iterations, len(salt), len(digest)), ("pbkdf2_sha256", "1000", 32, 64))
        self.assertNotIn(secret, fp)
        self.assertFalse(store.owner_secret_changed(secret))  # equal
        self.assertEqual(self.sql("SELECT value FROM meta WHERE key = 'owner_secret_fp'")[0][0], fp)

        client_id = self.add_client(store)
        live = self.sign_in(store, client_id)
        used_code = live["code"]
        pending = self.add_pending(store, client_id)
        unused_code = fresh("ac")
        store.approve_pending(
            hash_secret(self.add_pending(store, client_id)), code_hash=hash_secret(unused_code), code_ttl=300
        )

        self.assertTrue(store.owner_secret_changed(secret + "x"))  # changed: revoke all
        self.assertEqual(self.sql("SELECT revoked_reason FROM grants"), [("owner secret changed",)])
        self.assertIsNone(store.get_pending(hash_secret(pending)))
        self.assertIsNone(store.get_code(hash_secret(unused_code)))
        self.assertIsNotNone(store.get_code(hash_secret(used_code)))  # kept for reuse detection
        self.assertNotEqual(self.sql("SELECT value FROM meta WHERE key = 'owner_secret_fp'")[0][0], fp)
        self.assertFalse(store.owner_secret_changed(secret + "x"))

    def test_survives_reopen_and_iteration_change(self):
        secret = "TEST-ONLY-" + secrets.token_urlsafe(24)
        self.open().owner_secret_changed(secret)
        with mock.patch.object(auth_store, "SECRET_FP_ITERATIONS", 2000):
            # The stored iteration count is used to compare.
            self.assertFalse(self.open().owner_secret_changed(secret))

    def test_damaged_fingerprint_counts_as_changed(self):
        secret = "TEST-ONLY-" + secrets.token_urlsafe(24)
        store = self.open()
        for damaged in (
            "garbage",
            "pbkdf2_sha256$x$00$00",
            "md5$1000$00$00",
            "pbkdf2_sha256$0$00$00",
            "pbkdf2_sha256$99999999999$00$00",
            "pbkdf2_sha256$1000$$00",
        ):
            with self.subTest(damaged=damaged):
                self.write_sql("INSERT OR REPLACE INTO meta (key, value) VALUES ('owner_secret_fp', ?)", (damaged,))
                self.assertTrue(store.owner_secret_changed(secret))

    def test_default_iterations(self):
        self.iterations.stop()
        try:
            self.assertEqual(auth_store.SECRET_FP_ITERATIONS, 600_000)
        finally:
            self.iterations.start()


class SetupSessions(StoreCase):
    """The setup page's sessions, attempts and salt (additive tables: schema version 1)."""

    def test_a_session_lasts_30_minutes_and_only_its_hash_is_kept(self):
        store = self.open()
        session_id = fresh("sid")
        self.assertEqual(store.create_setup_session(hash_secret(session_id), ip="203.0.113.7"), (1, []))
        row = store.get_setup_session(hash_secret(session_id))
        self.assertEqual((row["ip"], row["expires_at"] - row["created_at"]), ("203.0.113.7", 1800))
        self.assertIsNone(store.get_setup_session(session_id))  # the raw id is no key
        with open(self.path, "rb") as fh:
            self.assertNotIn(session_id.encode(), fh.read())
        self.clock.advance(1799)
        self.assertIsNotNone(store.get_setup_session(hash_secret(session_id)))
        self.clock.advance(1)
        self.assertIsNone(store.get_setup_session(hash_secret(session_id)))
        self.assertEqual(store.list_setup_sessions(), [])

    def test_a_fourth_session_ends_the_oldest(self):
        store = self.open()
        hashes = [hash_secret(fresh("sid")) for _ in range(5)]
        for n, id_hash in enumerate(hashes[:3], 1):
            self.assertEqual(store.create_setup_session(id_hash, ip="a"), (n, []))
            self.clock.advance(1)
        self.assertEqual(store.create_setup_session(hashes[3], ip="a"), (3, [hashes[0]]))
        self.assertEqual([row["id_hash"] for row in store.list_setup_sessions()], hashes[1:4])
        # Expired rows make room first: nobody live is ended for them.
        self.clock.advance(1799)
        self.assertEqual(store.create_setup_session(hashes[4], ip="a"), (2, []))

    def test_delete_one_and_all(self):
        store = self.open()
        first, second = hash_secret(fresh("sid")), hash_secret(fresh("sid"))
        store.create_setup_session(first, ip="a")
        store.create_setup_session(second, ip="b")
        self.assertTrue(store.delete_setup_session(first))
        self.assertFalse(store.delete_setup_session(first))
        self.assertEqual(store.delete_setup_sessions(), 1)
        self.assertEqual(store.list_setup_sessions(), [])

    def test_a_changed_owner_secret_ends_the_sessions_and_makes_a_new_salt(self):
        store = self.open()
        store.owner_secret_changed(fresh("owner"))
        salt = store.setup_kdf_salt()
        store.create_setup_session(hash_secret(fresh("sid")), ip="a")
        store.add_setup_attempt("garmin_login", "submit")
        self.assertTrue(store.owner_secret_changed(fresh("owner")))
        self.assertEqual(store.list_setup_sessions(), [])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM meta WHERE key = 'setup_kdf_salt'")[0][0], 0)
        self.assertNotEqual(store.setup_kdf_salt(), salt)
        # The attempts stay: they protect the Garmin account, whoever holds the secret.
        self.assertEqual(len(store.setup_attempt_times("garmin_login", 0)), 1)

    def test_the_consent_binding_key_is_made_once_and_a_damaged_one_replaced(self):
        store = self.open()
        key = store.consent_binding_key()
        self.assertEqual(len(key), 32)
        self.assertEqual(store.consent_binding_key(), key)
        self.assertEqual(self.sql("SELECT value FROM meta WHERE key = 'consent_binding_key'"), [(key.hex(),)])
        db = sqlite3.connect(self.path)
        db.execute("UPDATE meta SET value = 'not hex' WHERE key = 'consent_binding_key'")
        db.commit()
        db.close()
        fresh_key = store.consent_binding_key()
        self.assertEqual(len(fresh_key), 32)
        self.assertNotEqual(fresh_key, key)

    def test_attempts_are_counted_by_kind_window_and_outcome_and_purged_after_a_day(self):
        store = self.open()
        start = self.clock()
        store.add_setup_attempt("garmin_login", "submit")
        self.clock.advance(100)
        store.add_setup_attempt("garmin_login", "rate_limited")
        store.add_setup_attempt("garmin_key", "submit")
        self.assertEqual(store.setup_attempt_times("garmin_login", 0), [start, start + 100])
        self.assertEqual(store.setup_attempt_times("garmin_login", start), [start + 100])
        self.assertEqual(store.setup_attempt_times("garmin_login", 0, "rate_limited"), [start + 100])
        self.assertEqual(store.setup_attempt_times("garmin_key", 0, "rate_limited"), [])
        store.close()
        again = self.open()  # the cap survives a restart
        self.assertEqual(len(again.setup_attempt_times("garmin_login", 0)), 2)
        self.clock.advance(86400 - 100)
        again.purge()
        self.assertEqual(again.setup_attempt_times("garmin_login", 0), [start + 100])

    def test_purge_drops_expired_sessions(self):
        store = self.open()
        store.create_setup_session(hash_secret(fresh("sid")), ip="a")
        self.clock.advance(1800)
        store.purge()
        self.assertEqual(self.sql("SELECT COUNT(*) FROM setup_sessions")[0][0], 0)

    def test_a_session_of_another_database_is_not_found(self):
        id_hash = hash_secret(fresh("sid"))
        self.open().create_setup_session(id_hash, ip="a")
        self.assertIsNone(self.open(os.path.join(self.dir, "other.sqlite")).get_setup_session(id_hash))

    def test_the_tables_are_additive_so_the_schema_version_stays_1(self):
        self.open().create_setup_session(hash_secret(fresh("sid")), ip="a")
        self.assertEqual(auth_store.SCHEMA_VERSION, 1)
        self.assertEqual(self.sql("SELECT value FROM meta WHERE key = 'schema_version'")[0][0], "1")
        # A server from before the setup page (its schema without the new tables) opens the file as it is.
        old_schema = tuple(s for s in auth_store.SCHEMA if "setup_" not in s)
        with mock.patch.object(auth_store, "SCHEMA", old_schema):
            self.assertEqual(check_writable(self.path), [])


if __name__ == "__main__":
    unittest.main()
