"""Tests for setup_keys: the setup page's keys and the sealed Personal API key.

    cd ext && python -m unittest discover -s tests -t tests -p test_setup_keys.py -v

The derivation and the CSRF token are standard library only. The sealing
tests need the `cryptography` package and skip without it (the
standard-library leg). Secrets and keys are fake values made at run time.
"""

from __future__ import annotations

import datetime
import hashlib
import hmac
import importlib.util
import os
import secrets
import stat
import sys
import tempfile
import unittest
from unittest import mock

EXT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # ext/: the modules under test
sys.path.insert(0, EXT)

import auth_store
import setup_keys

HAVE_CRYPTOGRAPHY = importlib.util.find_spec("cryptography") is not None
ROUNDS = 1000


def fake_secret():
    return "own_" + secrets.token_urlsafe(32)


def fake_key():
    return "gk_" + secrets.token_urlsafe(40)


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.db = os.path.join(self.tmp, "auth.sqlite")
        patch = mock.patch.object(auth_store, "SECRET_FP_ITERATIONS", ROUNDS)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(setup_keys._MASTERS.clear)
        self.secret = fake_secret()

    def store(self):
        store = auth_store.AuthStore(self.db)
        self.addCleanup(store.close)
        return store

    def keys(self, secret=None):
        store = self.store()
        store.owner_secret_changed(secret or self.secret)
        return setup_keys.for_store(store, secret or self.secret)


class Derivation(Case):
    def test_the_master_key_is_pbkdf2_at_the_fingerprints_cost_with_its_own_salt(self):
        salt = secrets.token_bytes(16)
        master = setup_keys.master_key(self.secret, salt)
        self.assertEqual(master, hashlib.pbkdf2_hmac("sha256", self.secret.encode(), salt, ROUNDS))
        with mock.patch.object(hashlib, "pbkdf2_hmac", side_effect=AssertionError("derived twice")):
            self.assertEqual(setup_keys.master_key(self.secret, salt), master)      # once per start
        self.assertNotEqual(setup_keys.master_key(self.secret, secrets.token_bytes(16)), master)
        self.assertNotEqual(setup_keys.master_key(fake_secret(), salt), master)
        self.assertEqual(len(setup_keys._MASTERS), 1)                               # no pile of old keys

    def test_purpose_keys_are_hkdf_expand_and_differ(self):
        master = secrets.token_bytes(32)
        expected = hmac.new(master, b"coach-mcp setup v1 csrf\x01", hashlib.sha256).digest()
        self.assertEqual(setup_keys.purpose_key(master, "csrf"), expected)
        self.assertNotEqual(setup_keys.purpose_key(master, "garmin-key"), expected)

    def test_the_salt_is_made_once_and_is_not_the_fingerprints(self):
        store = self.store()
        store.owner_secret_changed(self.secret)
        salt = store.setup_kdf_salt()
        self.assertEqual(len(salt), 16)
        self.assertEqual(store.setup_kdf_salt(), salt)
        with store._read() as db:
            fingerprint = db.execute("SELECT value FROM meta WHERE key = 'owner_secret_fp'").fetchone()["value"]
        self.assertNotIn(salt.hex(), fingerprint)
        self.assertNotIn(setup_keys.master_key(self.secret, salt).hex(), fingerprint)

    def test_a_damaged_salt_row_is_replaced(self):
        store = self.store()
        with store._tx() as db:
            db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('setup_kdf_salt', 'zz')")
        self.assertEqual(len(store.setup_kdf_salt()), 16)

    def test_repr_hides_the_keys(self):
        self.assertEqual(repr(self.keys()), "SetupKeys(<hidden>)")
        with self.assertRaises(ValueError):
            setup_keys.SetupKeys(b"short")


class Csrf(Case):
    def test_token_is_an_hmac_of_the_session_hash_under_the_server_key(self):
        master = secrets.token_bytes(32)
        keys = setup_keys.SetupKeys(master)
        session = auth_store.hash_secret("session-id")
        expected = hmac.new(setup_keys.purpose_key(master, "csrf"), ("setup-csrf-v1" + session).encode(),
                            hashlib.sha256).hexdigest()
        self.assertEqual(keys.csrf_token(session), expected)
        self.assertTrue(keys.csrf_ok(session, expected))

    def test_refusals(self):
        keys = self.keys()
        session, other = auth_store.hash_secret("a"), auth_store.hash_secret("b")
        token = keys.csrf_token(session)
        for given in (None, "", token[:-1], token + "0", token.upper(), keys.csrf_token(other), session, "é" * 64):
            self.assertFalse(keys.csrf_ok(session, given), repr(given)[:12])
        # A leaked session row (the hash) makes no token: another server key gives another token.
        self.assertFalse(setup_keys.SetupKeys(secrets.token_bytes(32)).csrf_ok(session, token))

    def test_the_token_changes_with_the_owner_secret(self):
        session = auth_store.hash_secret("a")
        before = self.keys().csrf_token(session)
        self.assertEqual(self.keys().csrf_token(session), before)           # a restart keeps it
        self.assertNotEqual(self.keys(fake_secret()).csrf_token(session), before)


@unittest.skipUnless(HAVE_CRYPTOGRAPHY, "needs cryptography")
class SealedKey(Case):
    def setUp(self):
        super().setUp()
        self.folder = setup_keys.folder_for(self.db)
        self.key = fake_key()

    def test_folder_is_beside_the_sign_in_database(self):
        self.assertEqual(self.folder, os.path.join(self.tmp, "setup"))
        self.assertEqual(setup_keys.folder_for("/data/auth.sqlite"), "/data/setup")

    def test_round_trip_modes_and_no_plain_key_on_disk(self):
        keys = self.keys()
        self.assertFalse(setup_keys.has_stored_key(self.folder))
        self.assertIsNone(setup_keys.load_key(keys, self.folder))
        setup_keys.store_key(keys, self.folder, self.key, 90, datetime.date(2026, 12, 2))
        self.assertTrue(setup_keys.has_stored_key(self.folder))
        self.assertEqual(stat.S_IMODE(os.stat(self.folder).st_mode), 0o700)
        for name in os.listdir(self.folder):
            path = os.path.join(self.folder, name)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600, name)
            with open(path, "rb") as handle:
                self.assertNotIn(self.key.encode(), handle.read(), name)
        self.assertEqual(sorted(os.listdir(self.folder)), ["garmin-key.json", "garmin-key.sealed"])
        self.assertEqual(setup_keys.load_key(keys, self.folder), self.key)
        self.assertEqual(setup_keys.key_expires_on(self.folder), datetime.date(2027, 3, 2))
        # A restart (new keys from the same secret and salt) still opens it.
        setup_keys._MASTERS.clear()
        self.assertEqual(setup_keys.load_key(self.keys(), self.folder), self.key)

    def test_a_fresh_nonce_every_time(self):
        keys = self.keys()
        self.assertNotEqual(keys.seal(self.key), keys.seal(self.key))
        self.assertEqual(keys.unseal(keys.seal(self.key)), self.key)

    def test_unknown_lifetime_stores_no_date_and_drops_an_old_one(self):
        keys = self.keys()
        setup_keys.store_key(keys, self.folder, self.key, 30)
        self.assertIsNotNone(setup_keys.key_expires_on(self.folder))
        for lifetime in (0, None, 31):
            setup_keys.store_key(keys, self.folder, self.key, lifetime)
            self.assertIsNone(setup_keys.key_expires_on(self.folder))
        self.assertEqual(setup_keys.load_key(keys, self.folder), self.key)

    def test_a_changed_owner_secret_makes_the_key_unreadable_and_deletes_it(self):
        store = self.store()
        store.owner_secret_changed(self.secret)
        setup_keys.store_key(setup_keys.for_store(store, self.secret), self.folder, self.key, 365)
        with open(os.path.join(self.folder, setup_keys.SEALED_NAME), encoding="ascii") as handle:
            copy = handle.read()
        new_secret = fake_secret()
        self.assertTrue(store.owner_secret_changed(new_secret))      # deletes the salt
        keys = setup_keys.for_store(store, new_secret)
        with self.assertLogs("garmin_ext.setup", "WARNING") as logs:
            self.assertIsNone(setup_keys.load_key(keys, self.folder))
        self.assertEqual(logs.output, ["WARNING:garmin_ext.setup:" + setup_keys.LOG_UNREADABLE])
        self.assertNotIn(self.key, logs.output[0])
        self.assertEqual(os.listdir(self.folder), [])
        # With the salt gone, this database plus the old secret no longer open a copy of the file either.
        self.assertIsNone(setup_keys.for_store(store, self.secret).unseal(copy))

    def test_a_domain_change_keeps_the_key_readable(self):
        # Nothing of PUBLIC_URL is in the derivation or the associated data.
        keys = self.keys()
        setup_keys.store_key(keys, self.folder, self.key, 365)
        with mock.patch.dict(os.environ, {"PUBLIC_URL": "https://other.example.com"}):
            setup_keys._MASTERS.clear()
            self.assertEqual(setup_keys.load_key(self.keys(), self.folder), self.key)

    def test_damaged_files_never_raise(self):
        keys = self.keys()
        sealed = keys.seal(self.key)
        for text in ("", "v1:", "v1:!!!", "v2:" + sealed[3:], sealed[:-4] + "AAAA", sealed[:20], "x" * 9000):
            os.makedirs(self.folder, exist_ok=True)
            with open(os.path.join(self.folder, setup_keys.SEALED_NAME), "w", encoding="ascii") as handle:
                handle.write(text)
            with self.assertLogs("garmin_ext.setup", "WARNING"):
                self.assertIsNone(setup_keys.load_key(keys, self.folder), text[:8])
            self.assertFalse(setup_keys.has_stored_key(self.folder))
        self.assertIsNone(keys.unseal("not sealed"))

    def test_a_file_that_cannot_be_read_is_kept(self):
        keys = self.keys()
        setup_keys.store_key(keys, self.folder, self.key, 365)
        path = os.path.join(self.folder, setup_keys.SEALED_NAME)
        for error in (PermissionError(13, "Permission denied", path), OSError(5, "Input/output error")):
            with self.subTest(error=type(error).__name__):
                with mock.patch.object(setup_keys, "open", create=True, side_effect=error), \
                        self.assertLogs("garmin_ext.setup", "WARNING") as logs:
                    self.assertIsNone(setup_keys.load_key(keys, self.folder))
                self.assertEqual(logs.output, ["WARNING:garmin_ext.setup:"
                                               + setup_keys.LOG_READ_FAILED % type(error).__name__])
                self.assertNotIn(path, logs.output[0])
                self.assertTrue(setup_keys.has_stored_key(self.folder))
        self.assertEqual(setup_keys.load_key(keys, self.folder), self.key)     # readable again: still there

    def test_a_file_that_is_not_ascii_is_deleted(self):
        keys = self.keys()
        os.makedirs(self.folder)
        with open(os.path.join(self.folder, setup_keys.SEALED_NAME), "wb") as handle:
            handle.write(b"v1:\xff\xfe")
        with self.assertLogs("garmin_ext.setup", "WARNING") as logs:
            self.assertIsNone(setup_keys.load_key(keys, self.folder))
        self.assertEqual(logs.output, ["WARNING:garmin_ext.setup:" + setup_keys.LOG_UNREADABLE])
        self.assertFalse(setup_keys.has_stored_key(self.folder))

    def test_a_symlinked_file_or_folder_is_refused(self):
        keys = self.keys()
        target = os.path.join(self.tmp, "elsewhere")
        with open(target, "w", encoding="ascii") as handle:
            handle.write(keys.seal(self.key))
        os.makedirs(self.folder)
        os.symlink(target, os.path.join(self.folder, setup_keys.SEALED_NAME))
        with self.assertLogs("garmin_ext.setup", "WARNING") as logs:
            self.assertIsNone(setup_keys.load_key(keys, self.folder))
        self.assertEqual(logs.output, ["WARNING:garmin_ext.setup:" + setup_keys.LOG_UNREADABLE])
        self.assertFalse(os.path.lexists(os.path.join(self.folder, setup_keys.SEALED_NAME)))
        os.rmdir(self.folder)
        os.mkdir(os.path.join(self.tmp, "real"))
        os.symlink(os.path.join(self.tmp, "real"), self.folder)
        with self.assertRaises(OSError):
            setup_keys.store_key(keys, self.folder, self.key, 30)

    def test_expiry_file_garbage_is_no_date(self):
        os.makedirs(self.folder)
        for text in ("", "[]", '{"expires_on": 5}', '{"expires_on": "soon"}'):
            with open(os.path.join(self.folder, setup_keys.META_NAME), "w", encoding="ascii") as handle:
                handle.write(text)
            self.assertIsNone(setup_keys.key_expires_on(self.folder))


if __name__ == "__main__":
    unittest.main()
