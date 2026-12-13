"""Tests for auth_config: the sign-in constants and the environment check.

    cd ext && python -m unittest discover -s tests -t tests -p "test_auth_config*.py" -v

Standard library only; runs on Python 3.10+. Every secret here is a fake
made at run time and is never printed.
"""

from __future__ import annotations

import dataclasses
import os
import secrets
import sys
import unittest

EXT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # ext/: the modules under test
sys.path.insert(0, EXT)

import auth_config as ac
from auth_config import (
    ERR_A1,
    ERR_A2,
    ERR_A3,
    ERR_A4,
    ERR_A5,
    ERR_A6,
    ERR_A7,
    ERR_A8,
    ERR_A9,
    ERR_A11,
    ERR_A12,
)


def fake_secret():
    return "TEST-ONLY-" + secrets.token_urlsafe(24)


def a10(n):
    return ac.ERR_A10.format(n=n)


def good_env(**overrides):
    env = {
        "GARMIN_MCP_TRANSPORT": "streamable-http",
        "PUBLIC_URL": "https://coach.example.com",
        "OWNER_SECRET": fake_secret(),
    }
    for key, value in overrides.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    return env


class AuthRequired(unittest.TestCase):
    def test_truth_table(self):
        cases = {
            None: False,
            "": False,
            "stdio": False,
            " STDIO ": False,
            "Stdio": False,
            "streamable-http": True,
            "STREAMABLE-HTTP": True,
            "sse": True,
            "anything": True,
            "  ": True,  # not empty, not stdio: upstream refuses it too
        }
        for value, expected in cases.items():
            env = {} if value is None else {"GARMIN_MCP_TRANSPORT": value}
            with self.subTest(transport=value):
                self.assertIs(ac.auth_required(env), expected)


class Defaults(unittest.TestCase):
    def test_minimal_environment(self):
        env = good_env()
        config, errors = ac.config_from_environ(env)
        self.assertEqual(errors, [])
        self.assertEqual(config.public_url, "https://coach.example.com")
        self.assertEqual(config.owner_secret, env["OWNER_SECRET"])
        self.assertIsNone(config.static_bearer)
        self.assertEqual(config.extra_redirect_uris, ())
        self.assertEqual(config.db_path, ac.DEFAULT_AUTH_DB)
        self.assertEqual(config.db_path, "/data/auth.sqlite")

    def test_properties(self):
        config, _ = ac.config_from_environ(good_env(PUBLIC_URL="https://coach.example.com:8443"))
        self.assertEqual(config.resource_url, "https://coach.example.com:8443/mcp")
        self.assertEqual(config.consent_url, "https://coach.example.com:8443/consent")
        self.assertEqual(config.host, "coach.example.com:8443")
        config, _ = ac.config_from_environ(good_env())
        self.assertEqual(config.host, "coach.example.com")

    def test_constants(self):
        self.assertEqual(
            ac.CLAUDE_CALLBACKS, ("https://claude.ai/api/mcp/auth_callback", "https://claude.com/api/mcp/auth_callback")
        )
        self.assertEqual(ac.GRANT_TYPES, ("authorization_code", "refresh_token"))
        self.assertEqual(ac.VALID_SCOPES, ("offline_access",))
        self.assertEqual((ac.ACCESS_TTL, ac.REFRESH_TTL, ac.REFRESH_REUSE_GRACE), (3600, 30 * 86400, 30))
        self.assertEqual((ac.CODE_TTL, ac.PENDING_TTL, ac.MAX_SECRET_FAILURES), (300, 600, 3))
        self.assertEqual((ac.MAX_PENDING, ac.MAX_PENDING_PER_CLIENT, ac.MAX_CLIENTS), (1000, 5, 200))
        # V1-3: every stored client may hold its full share of consent requests,
        # so strangers' clients can never fill the table and refuse the owner's.
        self.assertGreaterEqual(ac.MAX_PENDING, ac.MAX_CLIENTS * ac.MAX_PENDING_PER_CLIENT)
        self.assertEqual(
            (ac.MAX_EXTRA_REDIRECTS, ac.MAX_STATE_LEN, ac.MAX_SCOPE_LEN, ac.EVICT_IDLE_DAYS), (10, 1024, 512, 7)
        )
        self.assertEqual(ac.CONSENT_PATH, "/consent")
        self.assertEqual(ac.ROOT_PRM_PATH, "/.well-known/oauth-protected-resource")
        self.assertEqual(ac.MCP_PATH, "/mcp")

    def test_static_bearer_and_extras_kept(self):
        token = fake_secret()
        env = good_env(
            MCP_BEARER_TOKEN=token,
            AUTH_DB="/tmp/x/auth.sqlite",
            ALLOWED_REDIRECT_URIS=" https://a.example/cb , ,https://B.example/cb?x=1,",
        )
        config, errors = ac.config_from_environ(env)
        self.assertEqual(errors, [])
        self.assertEqual(config.static_bearer, token)
        self.assertEqual(config.db_path, "/tmp/x/auth.sqlite")
        # Stripped, empties dropped, otherwise kept as written.
        self.assertEqual(config.extra_redirect_uris, ("https://a.example/cb", "https://B.example/cb?x=1"))

    def test_empty_values_count_as_unset(self):
        config, errors = ac.config_from_environ(good_env(MCP_BEARER_TOKEN="", AUTH_DB="", ALLOWED_REDIRECT_URIS=""))
        self.assertEqual(errors, [])
        self.assertIsNone(config.static_bearer)
        self.assertEqual(config.db_path, ac.DEFAULT_AUTH_DB)
        config, errors = ac.config_from_environ(good_env(AUTH_DB="   "))
        self.assertEqual((errors, config.db_path), ([], ac.DEFAULT_AUTH_DB))

    def test_config_is_frozen_and_repr_hides_secrets(self):
        token = fake_secret()
        env = good_env(MCP_BEARER_TOKEN=token)
        config, _ = ac.config_from_environ(env)
        text = repr(config) + str(config)
        self.assertNotIn(env["OWNER_SECRET"], text)
        self.assertNotIn(token, text)
        self.assertIn("https://coach.example.com", text)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            config.public_url = "https://other.example"  # type: ignore[misc]


class PublicUrl(unittest.TestCase):
    def check(self, value, expected, **extra):
        config, errors = ac.config_from_environ(good_env(PUBLIC_URL=value, **extra))
        self.assertEqual(errors, [], value)
        self.assertEqual(config.public_url, expected)

    def test_normalization(self):
        cases = {
            "https://Coach.Example.COM/": "https://coach.example.com",
            "HTTPS://coach.example.com": "https://coach.example.com",
            "https://coach.example.com:443": "https://coach.example.com",  # default port dropped
            "https://coach.example.com:443/": "https://coach.example.com",
            "https://coach.example.com:8443": "https://coach.example.com:8443",
            "  https://coach.example.com  ": "https://coach.example.com",
            "http://127.0.0.1:8334": "http://127.0.0.1:8334",
            "http://localhost:80": "http://localhost",  # default port dropped
            "http://LOCALHOST:8000/": "http://localhost:8000",
            "http://[::1]:8000": "http://[::1]:8000",
            "https://your-app.up.railway.app": "https://your-app.up.railway.app",
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.check(value, expected)

    def test_railway_public_domain_fallback(self):
        self.check(None, "https://your-app.up.railway.app", RAILWAY_PUBLIC_DOMAIN="your-app.up.railway.app")
        self.check(None, "https://your-app.up.railway.app", RAILWAY_PUBLIC_DOMAIN=" Your-App.up.railway.app ")
        self.check("", "https://your-app.up.railway.app", RAILWAY_PUBLIC_DOMAIN="your-app.up.railway.app")
        # PUBLIC_URL wins (a custom domain).
        self.check(
            "https://coach.example.com", "https://coach.example.com", RAILWAY_PUBLIC_DOMAIN="your-app.up.railway.app"
        )

    def test_platform_address_fallback(self):
        self.check(None, "https://coach-mcp-for-garmin.onrender.com", **RENDER_ENV)
        self.check(
            None,
            "https://coach-mcp-for-garmin.onrender.com",
            **{**RENDER_ENV, "RENDER_EXTERNAL_URL": " https://Coach-MCP-for-Garmin.onrender.com/ "},
        )
        self.check(None, "https://coach-mcp-for-garmin.fly.dev", **FLY_ENV)
        self.check(None, "https://coach-mcp-for-garmin.up.railway.app", **RAILWAY_ENV)
        # PUBLIC_URL wins on every platform (a custom domain).
        for env in (RAILWAY_ENV, RENDER_ENV, FLY_ENV):
            with self.subTest(env=env):
                self.check("https://coach.example.com", "https://coach.example.com", **env)
        # Each platform reads only its own variable: a Railway domain copied onto Render or Fly.io is not used.
        _, errors = ac.config_from_environ(
            good_env(PUBLIC_URL=None, RENDER="true", RENDER_SERVICE_ID="srv", RAILWAY_PUBLIC_DOMAIN="x.up.railway.app")
        )
        self.assertEqual(errors, [ERR_A1])
        config, errors = ac.config_from_environ(
            good_env(PUBLIC_URL=None, RAILWAY_PUBLIC_DOMAIN="x.up.railway.app", **FLY_ENV)
        )
        self.assertEqual((config.public_url, errors), ("https://coach-mcp-for-garmin.fly.dev", []))

    def test_platform_address_must_pass_a2_and_a3(self):
        for url, expected in (
            ("http://coach-mcp-for-garmin.onrender.com", [ERR_A2]),
            ("http://127.0.0.1:10000", [ERR_A2]),
            ("https://coach-mcp-for-garmin.onrender.com/path", [ERR_A3]),
            ("coach-mcp-for-garmin", [ERR_A2, ERR_A3]),
        ):
            with self.subTest(url=url):
                _, errors = ac.config_from_environ(
                    good_env(PUBLIC_URL=None, **{**RENDER_ENV, "RENDER_EXTERNAL_URL": url})
                )
                self.assertEqual(errors, expected)
        for name, expected in (("bad name", [ERR_A3]), ("x/y", [ERR_A3]), ("user@x", [ERR_A3])):
            with self.subTest(fly=name):
                _, errors = ac.config_from_environ(good_env(PUBLIC_URL=None, **{**FLY_ENV, "FLY_APP_NAME": name}))
                self.assertEqual(errors, expected)

    def test_render_without_its_address_is_a1(self):
        _, errors = ac.config_from_environ(good_env(PUBLIC_URL=None, **{**RENDER_ENV, "RENDER_EXTERNAL_URL": " "}))
        self.assertEqual(errors, [ERR_A1])

    def test_a1_names_every_source(self):
        for name in ("PUBLIC_URL", "RAILWAY_PUBLIC_DOMAIN", "RENDER_EXTERNAL_URL", "FLY_APP_NAME"):
            self.assertIn(name, ERR_A1)

    def test_railway_domain_must_pass_a3(self):
        _, errors = ac.config_from_environ(good_env(PUBLIC_URL=None, RAILWAY_PUBLIC_DOMAIN="x.example/path"))
        self.assertEqual(errors, [ERR_A3])

    def test_a1_unset(self):
        for env in (good_env(PUBLIC_URL=None), good_env(PUBLIC_URL="  ", RAILWAY_PUBLIC_DOMAIN=" ")):
            config, errors = ac.config_from_environ(env)
            self.assertIsNone(config)
            self.assertEqual(errors, [ERR_A1])

    def test_http_loopback_allowed_off_railway(self):
        for value in ("http://127.0.0.1:8334", "http://localhost:8000", "http://[::1]:9"):
            with self.subTest(value=value):
                config, errors = ac.config_from_environ(good_env(PUBLIC_URL=value))
                self.assertEqual(errors, [])

    def test_http_refused_on_railway(self):
        for name in ac.RAILWAY_DEPLOYMENT_VARS:
            with self.subTest(var=name):
                _, errors = ac.config_from_environ(good_env(PUBLIC_URL="http://127.0.0.1:8334", **{name: "x"}))
                self.assertEqual(errors, [ERR_A2])
        for env in (RENDER_ENV, FLY_ENV):
            with self.subTest(env=env):
                _, errors = ac.config_from_environ(good_env(PUBLIC_URL="http://127.0.0.1:8334", **env))
                self.assertEqual(errors, [ERR_A2])
                env = good_env(ALLOWED_ORIGINS="http://localhost:6274", **env)
                self.assertEqual(ac.config_from_environ(env)[1], [ac.ERR_A13.format(n=1)])
        # Present but blank does not count; https is fine on Railway.
        _, errors = ac.config_from_environ(good_env(PUBLIC_URL="http://127.0.0.1:8334", RAILWAY_PROJECT_ID=" "))
        self.assertEqual(errors, [])
        _, errors = ac.config_from_environ(good_env(RAILWAY_DEPLOYMENT_ID="d"))
        self.assertEqual(errors, [])

    def test_a2_scheme(self):
        cases = {
            "http://example.com": [ERR_A2],
            "http://127.0.0.2:80": [ERR_A2],  # only the three loopback names
            "ftp://coach.example.com": [ERR_A2],
            "coach.example.com": [ERR_A2, ERR_A3],  # no scheme: also no host
            "http://example.com/mcp": [ERR_A2, ERR_A3],
            "http://[::1": [ERR_A2, ERR_A3],  # unparseable
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                config, errors = ac.config_from_environ(good_env(PUBLIC_URL=value))
                self.assertIsNone(config)
                self.assertEqual(errors, expected)

    def test_a3_origin_only(self):
        for value in (
            "https://coach.example.com/mcp",
            "https://coach.example.com/x/",
            "https://coach.example.com?a=1",
            "https://coach.example.com/?",
            "https://coach.example.com#x",
            "https://coach.example.com/#",
            "https://user:pass@coach.example.com",
            "https://user@coach.example.com",
            "https://@coach.example.com",
            "https://",
            "https:///path",
            "https://coach.example.com:99999",
            "https://coach.example.com:abc",
            "https://coach.example.com:0",
            "https://exa mple.com",
            "https://coach%2eexample.com",
            "https://[zz::1]",
            "https://[::1",
        ):
            with self.subTest(value=value):
                config, errors = ac.config_from_environ(good_env(PUBLIC_URL=value))
                self.assertIsNone(config)
                self.assertEqual(errors, [ERR_A3])


class OwnerSecret(unittest.TestCase):
    def errors(self, secret, **extra):
        return ac.config_from_environ(good_env(OWNER_SECRET=secret, **extra))[1]

    def test_a4_not_set(self):
        self.assertEqual(self.errors(None), [ERR_A4])
        self.assertEqual(self.errors(""), [ERR_A4])

    def test_a5_shape(self):
        base = "abcdefghijklmnopqrstuvwxyz0123456789"
        for secret in (
            base[:31],  # too short
            (base * 8)[:257],  # too long
            " " + base,  # leading space
            base + " ",  # trailing space
            "   ",  # blank
            base[:20] + "\t" + base[:20],  # tab is not printable
            base[:20] + "\n" + base[:20],
            base[:30] + "éé",  # not ASCII
            base[:30] + "\x7f\x7f",
        ):
            with self.subTest(length=len(secret)):
                self.assertEqual(self.errors(secret), [ERR_A5])

    def test_a5_bounds_pass(self):
        base = "q7Xk2m9W:z4Lw7Q!4kx92mK9mzq2w74xm4z9XQ7k2wT#aR8vN0e"  # random-looking: 16+ pieces (A17)
        self.assertEqual(self.errors(base[:32]), [])
        self.assertEqual(self.errors((base * 6)[:256]), [])
        self.assertEqual(self.errors("q 7 X k 2 m 9 W z 4 L w 7 Q ! x 9"), [])  # inner spaces are fine

    def test_a6_only_after_a5(self):
        self.assertEqual(self.errors("ab" * 16), [ERR_A6])
        self.assertEqual(self.errors("abcdefghijk" * 3), [ERR_A6])  # 11 distinct characters
        self.assertEqual(self.errors("q7Xk2m9W:zL!" * 3), [ac.ERR_A17])  # 12, but repeats: A17
        self.assertEqual(self.errors("q7Xk2m9W:zL!Tw4e8Rb1Ny5u3Hc6Vj0P"), [])  # 12+ different, no repeats
        self.assertEqual(self.errors("ab" * 10), [ERR_A5])  # A5 wins, A6 not checked

    def test_a7_same_as_bearer(self):
        secret = fake_secret()
        self.assertEqual(self.errors(secret, MCP_BEARER_TOKEN=secret), [ERR_A7])
        # Checked only when both values are valid on their own.
        # 10 different characters: a valid bearer, a too simple owner secret.
        ten = "q7xk2m9wz4zw7q4kx92mk9mzq2w74xm4z9xq7k2w"
        self.assertEqual(self.errors(ten, MCP_BEARER_TOKEN=ten), [ERR_A6])
        spaced = "a b c d e f g h i j k l m n o p q"  # a valid owner secret, not a valid bearer
        self.assertEqual(self.errors(spaced, MCP_BEARER_TOKEN=spaced), [ERR_A8])


class OwnerSecretStrength(unittest.TestCase):
    """Security review S6: an OWNER_SECRET built from repeats, runs or common words (below the 16 pieces
    MCP_BEARER_TOKEN needs) warned in 1.4.1 and is refused from 1.4.2 with one fixed line, ERR_A17."""

    WEAK = ("passwordpassword1234567890abcdef", "abcdefghijklaaaaaaaaaaaaaaaaaaaa", "qwertyuiopasdfghjklzxcvbnm123456")

    def test_a_guessable_secret_is_refused(self):
        for secret in self.WEAK:
            with self.subTest(pieces=ac.bearer_pieces(secret)):
                config, errors = ac.config_from_environ(good_env(OWNER_SECRET=secret))
                self.assertIsNone(config)
                self.assertEqual(errors, [ac.ERR_A17])
                self.assertFalse(ac.static_bearer_ok(secret))  # the same values MCP_BEARER_TOKEN must not be
                self.assertNotIn(secret, ac.ERR_A17)
        self.assertNotIn("\n", ac.ERR_A17)

    def test_a6_and_a5_come_first(self):
        self.assertEqual(ac.config_from_environ(good_env(OWNER_SECRET="ab" * 16))[1], [ERR_A6])
        self.assertEqual(ac.config_from_environ(good_env(OWNER_SECRET="ab" * 10))[1], [ERR_A5])

    def test_the_floor_is_the_bearer_floor(self):
        # 16 pieces pass, 15 do not: fifteen random characters plus one run of 17 ("abc...q") is 16 pieces.
        base = "Zk3$Wq9!Lm2^Tx7"
        self.assertEqual(ac.bearer_pieces(base + "abcdefghijklmnopq"), 16)
        self.assertEqual(ac.config_from_environ(good_env(OWNER_SECRET=base + "abcdefghijklmnopq"))[1], [])
        self.assertEqual(ac.bearer_pieces(base[:-1] + "abcdefghijklmnopqr"), 15)
        self.assertEqual(
            ac.config_from_environ(good_env(OWNER_SECRET=base[:-1] + "abcdefghijklmnopqr"))[1], [ac.ERR_A17]
        )

    def test_generated_secrets_always_pass(self):
        import random

        rng = random.Random(7)
        railway_cli = "23456789abcdefghjkmnpqrstuvwxyz"  # docs/maintenance.md's Railway CLI line
        setup_sh = "23456789abcdefghjkmnpqrstuvwxyz"  # scripts/setup.sh's ALPHABET (deploy.sh's too)
        template = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"  # the Railway template
        for _ in range(2000):
            raw = "".join(rng.choice(setup_sh) for _ in range(40))
            for secret in (
                secrets.token_urlsafe(32),
                secrets.token_hex(32),
                "-".join("".join(rng.choice(railway_cli) for _ in range(5)) for _ in range(6)),
                "-".join(raw[i : i + 5] for i in range(0, 40, 5)),
                "".join(rng.choice(template) for _ in range(48)),
            ):
                if len(set(secret)) < ac.OWNER_SECRET_MIN_DISTINCT:
                    continue  # A6's own (rare) refusal; new_owner_secret draws again for it
                self.assertEqual(ac.config_from_environ(good_env(OWNER_SECRET=secret))[1], [], secret)

    def test_no_warning_lines_any_more(self):
        for secret in self.WEAK + ("ab" * 16, None, fake_secret()):
            self.assertEqual(ac.owner_value_warnings(good_env(OWNER_SECRET=secret)), [])

    def test_stdio_needs_no_secret(self):
        # The local install (coach-garmin, the .mcpb) runs over stdio: no sign-in, so no secret is read.
        self.assertFalse(ac.auth_required(good_env(OWNER_SECRET=self.WEAK[0], GARMIN_MCP_TRANSPORT="stdio")))


class StaticBearer(unittest.TestCase):
    def errors(self, token):
        return ac.config_from_environ(good_env(MCP_BEARER_TOKEN=token))[1]

    def test_a8(self):
        for token in (
            "a" * 31,
            "a" * 513,
            "bad token" * 5,
            "a" * 40 + "+",
            "a" * 40 + "/",
            "a" * 40 + "=",
            " " + "a" * 40,
            "a" * 40 + "\n",
            "é" * 40,
        ):
            with self.subTest(length=len(token)):
                self.assertEqual(self.errors(token), [ERR_A8])

    def test_valid(self):
        for token in (
            "q7xk2m9wz4zw7q4kx92mk9mzq2w74xm4z9xq7k2w",
            "Kq3vZ8pW1xLr7NdY0sHf4cJm9bTg6uEa.~_-",
            ("Kq3vZ8pW1xLr7NdY0sHf4cJm9bTg6uEaQ2wR5yI-" + secrets.token_urlsafe(384))[:512],
            secrets.token_urlsafe(32),
            secrets.token_hex(32),
            secrets.token_hex(16),
        ):
            with self.subTest(length=len(token)):
                self.assertEqual(self.errors(token), [])

    def test_a8_too_few_different_characters(self):
        # Hand-picked tokens that skip the owner-secret page: refused like a too-simple owner secret.
        for token in ("a" * 32, "a" * 512, "password" * 4, "0" * 31 + "1", "Az09._~-" * 5, "abcdefghi" * 4):
            with self.subTest(token=token[:12]):
                self.assertEqual(self.errors(token), [ERR_A8])
        self.assertEqual((ac.STATIC_BEARER_MIN_DISTINCT, ac.STATIC_BEARER_MIN_DISTINCT_SHORT), (10, 7))
        self.assertIn("at least 7 of them different (10 from 64 characters)", ERR_A8)
        for token in ("abcdef" * 6, "a1b2c3" * 11):  # 6 different characters, short and long
            with self.subTest(token=token[:12]):
                self.assertEqual(self.errors(token), [ERR_A8])

    def test_a_short_generated_token_with_few_different_characters_passes(self):
        # Verifier of final6 (F3): 32 hex digits (`openssl rand -hex 16`) have fewer than 10 different characters
        # about once in 10^4 (9.5 x 10^-5), so a generated token was refused about once in 10^4 and the test that
        # draws 500 of them failed about 1 run in 21. This one came from secrets.token_hex(16): 9 different.
        token = "c4f243f244c355c4f22452122c501904"
        self.assertEqual(len(set(token)), 9)
        self.assertGreaterEqual(ac.bearer_pieces(token), ac.STATIC_BEARER_MIN_PIECES)
        self.assertEqual(self.errors(token), [])
        # from 64 characters the floor stays 10: a 64-character token of 9 different characters is refused
        self.assertEqual(self.errors((token * 2)[:64]), [ERR_A8])

    def test_a8_repeats_runs_and_common_words(self):
        # Security review N-3: 10 different characters, yet trivially guessable. Runs (abc, 987, aaa), a stretch
        # repeated from earlier in the token and a common password word count as one piece each, case ignored.
        for token in (
            "0123456789" * 4,
            "passwordpasswordpassword12345678",
            "a" * 31 + "bcdefghij",
            "abcdefghij" * 4,
            "0123456789" * 51 + "ab",
            "Az09._~-bc" * 4,
            "PasswordPassword2026Password2026",
            "abcdefghijklmnopqrstuvwxyz012345",
            "zyxwvutsrqponmlkjihgfedcba987654",
            "qwertyQWERTYasdfASDFzxcvZXCV1234567890",
            "TokenSecretAdminLogin-coach-garmin-test",
        ):
            with self.subTest(token=token[:12]):
                self.assertGreaterEqual(len(set(token)), ac.STATIC_BEARER_MIN_DISTINCT)
                self.assertLess(ac.bearer_pieces(token), ac.STATIC_BEARER_MIN_PIECES)
                self.assertEqual(self.errors(token), [ERR_A8])
        self.assertIn("not built from repeats, runs such as abc or 123, or common words", ERR_A8)

    def test_bearer_pieces(self):
        self.assertEqual(ac.bearer_pieces("abc"), 1)
        self.assertEqual(ac.bearer_pieces("ab"), 2)  # a run needs 3 characters
        self.assertEqual(ac.bearer_pieces("abab" * 2), 3)  # a, b, then "ababab" repeats from the start
        self.assertEqual(ac.bearer_pieces("x9PASSWORDq"), 4)  # case ignored
        self.assertEqual(ac.bearer_pieces("k2q8"), 4)

    def test_generated_urlsafe_and_short_hex_tokens_pass(self):
        for _ in range(500):
            for token in (secrets.token_urlsafe(32), secrets.token_hex(16)):
                self.assertEqual(self.errors(token), [], ac.bearer_pieces(token))

    def test_generated_hex_tokens_pass(self):
        # deploy.sh --rotate-token and the docs use `openssl rand -hex 32`: 64 hex digits, at most 16
        # different. Fewer than 10 happens about once in 10^12, so a rotation never stops the server.
        for _ in range(2000):
            token = secrets.token_hex(32)
            self.assertEqual(self.errors(token), [], len(set(token)))


class AuthDb(unittest.TestCase):
    def test_a9(self):
        for value in (
            "relative.sqlite",
            "data/auth.sqlite",
            "/data/",
            "/",
            " /data/auth.sqlite",
            "/data/auth.sqlite ",
            "/data/..",
            "/data/.",
            "/data/a\x00b",
            "~/auth.sqlite",
        ):
            with self.subTest(value=value):
                config, errors = ac.config_from_environ(good_env(AUTH_DB=value))
                self.assertIsNone(config)
                self.assertEqual(errors, [ERR_A9])

    def test_valid(self):
        config, errors = ac.config_from_environ(good_env(AUTH_DB="/var/lib/coach/auth.db"))
        self.assertEqual((errors, config.db_path), ([], "/var/lib/coach/auth.db"))


class Origins(unittest.TestCase):
    """ALLOWED_ORIGINS and ORIGIN_CHECK: the /mcp Origin check (owner_auth.OriginCheck)."""

    def test_defaults(self):
        config, errors = ac.config_from_environ(good_env())
        self.assertEqual((errors, config.extra_origins, config.origin_check), ([], (), True))
        self.assertEqual(
            config.allowed_origins, frozenset({"https://coach.example.com", "https://claude.ai", "https://claude.com"})
        )
        self.assertEqual(ac.CLAUDE_ORIGINS, ("https://claude.ai", "https://claude.com"))

    def test_entries_are_normalized_and_deduplicated(self):
        config, errors = ac.config_from_environ(
            good_env(ALLOWED_ORIGINS=" HTTP://LocalHost:6274 , ,https://App.example.com:443/,https://app.example.com")
        )
        self.assertEqual(errors, [])
        self.assertEqual(config.extra_origins, ("http://localhost:6274", "https://app.example.com"))
        self.assertIn("http://localhost:6274", config.allowed_origins)

    def test_bad_entries_are_numbered_without_the_value(self):
        for value in (
            "bad.example",
            "https://bad.example/path",
            "ftp://bad.example",
            "null",
            "https://u@bad.example",
            "https://bad.example?x",
            "https://bad.example:0",
            "https://bad.example:99999",
            "https://bad host",
            "*",
        ):
            with self.subTest(value=value):
                config, errors = ac.config_from_environ(good_env(ALLOWED_ORIGINS="https://ok.example," + value))
                self.assertIsNone(config)
                self.assertEqual(errors, [ac.ERR_A13.format(n=2)])
                self.assertNotIn(value, errors[0])

    def test_plain_http_only_on_loopback_and_never_on_railway(self):
        for value in ("http://localhost:6274", "http://127.0.0.1:8080", "http://[::1]:3000"):
            with self.subTest(value=value):
                config, errors = ac.config_from_environ(good_env(ALLOWED_ORIGINS=value))
                self.assertEqual(errors, [])
                self.assertEqual(len(config.extra_origins), 1)
        for value in ("http://app.example.com", "http://10.0.0.5:8080", "http://localhost.example.com"):
            with self.subTest(value=value):
                config, errors = ac.config_from_environ(good_env(ALLOWED_ORIGINS="https://ok.example," + value))
                self.assertIsNone(config)
                self.assertEqual(errors, [ac.ERR_A13.format(n=2)])
        env = good_env(ALLOWED_ORIGINS="http://localhost:6274", RAILWAY_SERVICE_ID="svc")
        self.assertEqual(ac.config_from_environ(env)[1], [ac.ERR_A13.format(n=1)])

    def test_at_most_ten(self):
        many = ",".join("https://o%d.example" % n for n in range(11))
        self.assertEqual(ac.config_from_environ(good_env(ALLOWED_ORIGINS=many))[1], [ac.ERR_A14])

    def test_origin_check_switch(self):
        for value, enabled in (("", True), ("on", True), (" ON ", True), ("off", False), ("Off", False)):
            with self.subTest(value=value):
                config, errors = ac.config_from_environ(good_env(ORIGIN_CHECK=value))
                self.assertEqual((errors, config.origin_check), ([], enabled))
        for value in ("no", "0", "false", "disabled"):
            with self.subTest(value=value):
                self.assertEqual(ac.config_from_environ(good_env(ORIGIN_CHECK=value))[1], [ac.ERR_A15])

    def test_normal_origin(self):
        cases = {
            "https://claude.ai": "https://claude.ai",
            "HTTPS://CLAUDE.AI:443": "https://claude.ai",
            "http://localhost:80": "http://localhost",
            "http://[::1]:8000": "http://[::1]:8000",
            "https://claude.ai/": "https://claude.ai",
            "null": None,
            "": None,
            "https://claude.ai//": None,
            "https://claude.ai#x": None,
            "https://claude.ai\n": None,
            "https://[::1": None,
            "https://claude.ai:x": None,
            "file:///x": None,
            "https://cl%61ude.ai": None,
            "https://" + "a" * 600: None,
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw[:30]):
                self.assertEqual(ac.normal_origin(raw), expected)


class RedirectUris(unittest.TestCase):
    def errors(self, value):
        return ac.config_from_environ(good_env(ALLOWED_REDIRECT_URIS=value))[1]

    def test_a10_each_entry_numbered_without_the_value(self):
        bad = [
            "http://x.example/cb",
            "https:///cb",
            "https://user@x.example/cb",
            "https://x.example/cb#frag",
            "https://x.example/cb#",
            "https://x.example/a b",
            "x.example/cb",
            "https://x.example/" + "a" * 500,
            "https://x.example:99999/cb",
            "javascript:alert(1)",
        ]
        for value in bad:
            with self.subTest(value=value):
                lines = self.errors("https://ok.example/cb," + value)
                self.assertEqual(lines, [a10(2)])
                self.assertNotIn(value, lines[0])

    def test_numbering_skips_empty_entries(self):
        self.assertEqual(self.errors(" , https://ok.example/cb , , http://bad.example/cb"), [a10(2)])

    def test_a11_at_most_ten(self):
        ten = ",".join(f"https://x{i}.example/cb" for i in range(10))
        self.assertEqual(self.errors(ten), [])
        eleven = ten + ",https://x10.example/cb"
        self.assertEqual(self.errors(eleven), [ERR_A11])
        # A10 lines come first, then A11.
        self.assertEqual(self.errors(eleven + ",http://bad.example/cb"), [a10(12), ERR_A11])

    def test_valid_entries(self):
        self.assertEqual(self.errors("https://claude.ai/api/mcp/auth_callback,https://x.example:8443/cb?a=1"), [])


class Order(unittest.TestCase):
    def test_e2e_bad_environment(self):
        # scripts/e2e-local.py expects exactly these four lines.
        env = good_env(PUBLIC_URL="http://example.com/mcp", OWNER_SECRET="short", MCP_BEARER_TOKEN="bad token")
        config, errors = ac.config_from_environ(env)
        self.assertIsNone(config)
        self.assertEqual(errors, [ERR_A2, ERR_A3, ERR_A5, ERR_A8])

    def test_every_error_in_order(self):
        extras = ",".join(f"https://x{i}.example/cb" for i in range(9))
        env = {
            "GARMIN_MCP_TRANSPORT": "SSE ",
            "PUBLIC_URL": "http://example.com/x",
            "OWNER_SECRET": "short",
            "MCP_BEARER_TOKEN": "bad token",
            "AUTH_DB": "relative.sqlite",
            "ALLOWED_REDIRECT_URIS": "http://bad.example/cb," + extras + ",https://u@x.example/cb",
        }
        config, errors = ac.config_from_environ(env)
        self.assertIsNone(config)
        self.assertEqual(errors, [ERR_A12, ERR_A2, ERR_A3, ERR_A5, ERR_A8, ERR_A9, a10(1), a10(11), ERR_A11])

    def test_a1_a4_a6_order(self):
        _, errors = ac.config_from_environ({"GARMIN_MCP_TRANSPORT": "sse"})
        self.assertEqual(errors, [ERR_A12, ERR_A1, ERR_A4])
        _, errors = ac.config_from_environ(good_env(PUBLIC_URL=None, OWNER_SECRET="ab" * 16, AUTH_DB="x"))
        self.assertEqual(errors, [ERR_A1, ERR_A6, ERR_A9])

    def test_a12_only_for_sse(self):
        for transport, expected in (("sse", [ERR_A12]), (" Sse ", [ERR_A12]), ("streamable-http", [])):
            with self.subTest(transport=transport):
                self.assertEqual(ac.config_from_environ(good_env(GARMIN_MCP_TRANSPORT=transport))[1], expected)


class NoSecretInErrors(unittest.TestCase):
    def test_no_error_line_carries_a_secret(self):
        owner, token = fake_secret(), fake_secret()
        environments = [
            good_env(OWNER_SECRET=owner, MCP_BEARER_TOKEN=owner),  # A7
            good_env(OWNER_SECRET=owner + " ", MCP_BEARER_TOKEN=token + "!"),  # A5, A8
            good_env(OWNER_SECRET=" " + owner, MCP_BEARER_TOKEN="x" + token + " "),  # A5, A8
            good_env(OWNER_SECRET=owner[:31], MCP_BEARER_TOKEN=token[:31]),  # A5, A8
            good_env(
                OWNER_SECRET=owner + "é",
                PUBLIC_URL="http://" + owner,
                AUTH_DB=owner,
                ALLOWED_REDIRECT_URIS="http://" + token + "/cb," + owner,
            ),
            good_env(OWNER_SECRET=owner * 7, MCP_BEARER_TOKEN=token * 13),  # too long
        ]
        for env in environments:
            _, errors = ac.config_from_environ(env)
            self.assertTrue(errors)
            for line in errors:
                for value in (owner, token, owner[:16], token[:16]):
                    self.assertNotIn(value, line)

    def test_never_raises(self):
        weird = [
            "",
            " ",
            "\x00",
            "http://[::1",
            "https://[",
            "https://:80",
            "https://a:b:c",
            "☃" * 100,
            "https://" + "a" * 5000,
            "%",
            "https://x:-1",
            "https://x:1.5",
            "[::1]",
            "//x",
        ]
        for value in weird:
            for key in (
                "PUBLIC_URL",
                "RAILWAY_PUBLIC_DOMAIN",
                "OWNER_SECRET",
                "MCP_BEARER_TOKEN",
                "AUTH_DB",
                "ALLOWED_REDIRECT_URIS",
                "GARMIN_MCP_TRANSPORT",
                "ALLOWED_ORIGINS",
                "ORIGIN_CHECK",
            ):
                with self.subTest(key=key, value=value[:20]):
                    config, errors = ac.config_from_environ(good_env(**{key: value}))
                    self.assertTrue(config is None or not errors)
                    self.assertIsInstance(errors, list)


RENDER_ENV = {
    "RENDER": "true",
    "RENDER_SERVICE_ID": "srv-test",
    "RENDER_EXTERNAL_URL": "https://coach-mcp-for-garmin.onrender.com",
}
FLY_ENV = {"FLY_APP_NAME": "coach-mcp-for-garmin", "FLY_MACHINE_ID": "machine-test"}
RAILWAY_ENV = {"RAILWAY_SERVICE_ID": "svc", "RAILWAY_PUBLIC_DOMAIN": "coach-mcp-for-garmin.up.railway.app"}
PLATFORM_ENVS = {"railway": RAILWAY_ENV, "render": RENDER_ENV, "fly": FLY_ENV, None: {}}


class EdgeHeader(unittest.TestCase):
    """EDGE_CLIENT_IP_HEADER (the lines the deploy docs quote, word for word)."""

    def test_texts(self):
        self.assertEqual(ac.EDGE_ENV, "EDGE_CLIENT_IP_HEADER")
        self.assertEqual(ac.EDGE_HEADERS, ("X-Real-IP", "CF-Connecting-IP", "Fly-Client-IP"))
        self.assertEqual(
            ac.ERR_E1,
            "EDGE_CLIENT_IP_HEADER is set but empty: delete the variable (on Railway, Render "
            "and Fly.io the server picks the platform's header) or set CF-Connecting-IP "
            "(Docker Compose behind a Cloudflare Tunnel)",
        )
        self.assertEqual(
            ac.ERR_E2,
            "EDGE_CLIENT_IP_HEADER must be X-Real-IP, CF-Connecting-IP or Fly-Client-IP; the value set is none of them",
        )
        self.assertEqual(
            ac.ERR_E3.format(header="CF-Connecting-IP", platform="Railway", default="X-Real-IP"),
            "EDGE_CLIENT_IP_HEADER=CF-Connecting-IP cannot be trusted on Railway: its edge does not "
            "overwrite that header, so a caller could forge it and get past the sign-in rate limits. "
            "Delete the variable (the server then reads X-Real-IP)",
        )
        self.assertTrue(ac.ERR_E4.startswith("EDGE_CLIENT_IP_HEADER=Fly-Client-IP is only for Fly.io"))
        for text in (ac.ERR_E1, ac.ERR_E2, ac.ERR_E3, ac.ERR_E4, ac.ERR_P1, ERR_A1, ERR_A4):
            self.assertTrue(text.isascii() and text.isprintable(), text)

    def test_the_matrix(self):
        # Every platform times every header: only the platform's own edge header passes there.
        allowed = {
            "railway": {"X-Real-IP"},
            "render": {"CF-Connecting-IP"},
            "fly": {"Fly-Client-IP"},
            None: {"X-Real-IP", "CF-Connecting-IP"},
        }
        for where, env in PLATFORM_ENVS.items():
            for header in ac.EDGE_HEADERS:
                with self.subTest(platform=where, header=header):
                    errors = ac.edge_header_errors({**env, "EDGE_CLIENT_IP_HEADER": f" {header} "})
                    if header in allowed[where]:
                        self.assertEqual(errors, [])
                        self.assertEqual(ac.effective_edge_header({**env, "EDGE_CLIENT_IP_HEADER": header}), header)
                    elif where is None:
                        self.assertEqual(errors, [ac.ERR_E4])
                    else:
                        self.assertEqual(
                            errors,
                            [
                                ac.ERR_E3.format(
                                    header=header, platform=ac.PLATFORM_NAMES[where], default=ac.EDGE_DEFAULTS[where]
                                )
                            ],
                        )

    def test_defaults_per_platform(self):
        expected = {"railway": "X-Real-IP", "render": "CF-Connecting-IP", "fly": "Fly-Client-IP", None: "X-Real-IP"}
        for where, env in PLATFORM_ENVS.items():
            with self.subTest(platform=where):
                self.assertEqual(ac.edge_header_errors(env), [])
                self.assertEqual(ac.effective_edge_header(env), expected[where])
                # Each default is a header that platform allows.
                self.assertIn(ac.effective_edge_header(env), ac.EDGE_ALLOWED[where])

    def test_effective_is_always_a_known_name(self):
        sentinel = "TEST-ONLY-" + secrets.token_hex(8)
        for value in ("", "  ", "x-real-ip", "X-Forwarded-For", "X-Real-IP\nfoo", "{bad}", sentinel):
            for where, env in PLATFORM_ENVS.items():
                with self.subTest(value=value, platform=where):
                    header = ac.effective_edge_header({**env, "EDGE_CLIENT_IP_HEADER": value})
                    self.assertEqual(header, ac.EDGE_DEFAULTS[where])

    def test_accepted(self):
        for env in (
            {},
            {"EDGE_CLIENT_IP_HEADER": "X-Real-IP"},
            {"EDGE_CLIENT_IP_HEADER": " CF-Connecting-IP "},
            {"EDGE_CLIENT_IP_HEADER": "X-Real-IP", "RAILWAY_PROJECT_ID": "p"},
            {"EDGE_CLIENT_IP_HEADER": "CF-Connecting-IP", "RAILWAY_PROJECT_ID": " "},
        ):
            with self.subTest(env=env):
                self.assertEqual(ac.edge_header_errors(env), [])

    def test_refused(self):
        sentinel = "TEST-ONLY-" + secrets.token_hex(8)
        cases = [
            ("", ac.ERR_E1),
            ("   ", ac.ERR_E1),
            ("x-real-ip", ac.ERR_E2),
            ("X-Forwarded-For", ac.ERR_E2),
            ("fly-client-ip", ac.ERR_E2),
            ("True-Client-IP", ac.ERR_E2),
            ("X-Real-IP CF-Connecting-IP", ac.ERR_E2),
            (sentinel, ac.ERR_E2),
        ]
        for value, expected in cases:
            for where, env in PLATFORM_ENVS.items():
                with self.subTest(value=value, platform=where):
                    errors = ac.edge_header_errors({**env, "EDGE_CLIENT_IP_HEADER": value})
                    self.assertEqual(errors, [expected])
                    self.assertNotIn(sentinel, "".join(errors))
        for name in ac.RAILWAY_DEPLOYMENT_VARS:
            with self.subTest(railway=name):
                env = {"EDGE_CLIENT_IP_HEADER": "CF-Connecting-IP", name: "x"}
                self.assertEqual(
                    ac.edge_header_errors(env),
                    [ac.ERR_E3.format(header="CF-Connecting-IP", platform="Railway", default="X-Real-IP")],
                )

    def test_more_than_one_platform_is_refused_never_guessed(self):
        for names, env in (
            ("Railway, Render", {**RAILWAY_ENV, **RENDER_ENV}),
            ("Railway, Fly.io", {**RAILWAY_ENV, **FLY_ENV}),
            ("Render, Fly.io", {**RENDER_ENV, **FLY_ENV}),
            ("Railway, Render, Fly.io", {**RAILWAY_ENV, **RENDER_ENV, **FLY_ENV}),
        ):
            for header in (None,) + ac.EDGE_HEADERS:
                with self.subTest(names=names, header=header):
                    full = dict(env) if header is None else {**env, "EDGE_CLIENT_IP_HEADER": header}
                    self.assertIsNone(ac.platform(full))
                    self.assertTrue(ac.on_platform(full))
                    self.assertEqual(ac.edge_header_errors(full), [ac.ERR_P1.format(names=names)])
                    self.assertEqual(ac.platform_public_url(full), "")
                    # The sign-in has no address of its own either, and plain http stays refused.
                    _, errors = ac.config_from_environ(good_env(PUBLIC_URL=None, **full))
                    self.assertEqual(errors, [ERR_A1])
                    _, errors = ac.config_from_environ(good_env(PUBLIC_URL="http://127.0.0.1:8080", **full))
                    self.assertEqual(errors, [ERR_A2])

    def test_platform_detection(self):
        self.assertIsNone(ac.platform({}))
        self.assertEqual(ac.platform(RAILWAY_ENV), "railway")
        self.assertEqual(ac.platform(RENDER_ENV), "render")
        self.assertEqual(ac.platform(FLY_ENV), "fly")
        # Each platform needs all of its own variables, with the exact value where one is fixed.
        for env in (
            {"RENDER": "true"},
            {"RENDER_SERVICE_ID": "srv"},
            {"RENDER": "false", "RENDER_SERVICE_ID": "srv"},
            {"RENDER": "1", "RENDER_SERVICE_ID": "srv"},
            {"RENDER": "true", "RENDER_SERVICE_ID": " "},
            {"FLY_APP_NAME": "x"},
            {"FLY_MACHINE_ID": "m"},
            {"FLY_APP_NAME": " ", "FLY_MACHINE_ID": "m"},
            {"RENDER_EXTERNAL_URL": "https://x.onrender.com"},
            {"RAILWAY_PUBLIC_DOMAIN": "x.up.railway.app"},
            {"FLY_REGION": "ams"},
        ):
            with self.subTest(env=env):
                self.assertIsNone(ac.platform(env))
                self.assertFalse(ac.on_platform(env))
                self.assertEqual(ac.effective_edge_header(env), "X-Real-IP")

    def test_on_railway_is_public(self):
        self.assertFalse(ac.on_railway({}))
        self.assertFalse(ac.on_railway({"RAILWAY_PROJECT_ID": "  "}))
        self.assertFalse(ac.on_railway({"RAILWAY_PUBLIC_DOMAIN": "x.up.railway.app"}))
        for name in ac.RAILWAY_DEPLOYMENT_VARS:
            self.assertTrue(ac.on_railway({name: "x"}), name)

    def test_deploy_neutral_texts(self):
        # Docker users see their own remedy too.
        self.assertIn("with Docker the tunnel's https://<hostname>", ERR_A1)
        self.assertIn("with Docker see docs/deploy-docker.md", ERR_A4)
        self.assertTrue(ERR_A4.startswith("OWNER_SECRET is not set: "))
        # 1.0.0 has no Railway template: deploy.sh is the only Railway path.
        self.assertIn("on Railway ./scripts/deploy.sh generates one", ERR_A4)
        self.assertNotIn("template", ERR_A4.lower())


class SetupPageSwitch(unittest.TestCase):
    def test_on_by_default_off_only_when_said(self):
        for value, expected in (
            (None, True),
            ("", True),
            ("on", True),
            (" ON ", True),
            ("off", False),
            (" Off ", False),
        ):
            with self.subTest(value=value):
                config, errors = ac.config_from_environ(good_env(SETUP_PAGE=value))
                self.assertEqual(errors, [])
                self.assertIs(config.setup_page, expected)
                self.assertIs(ac.setup_page_on(good_env(SETUP_PAGE=value)), expected)

    def test_any_other_value_is_refused_last(self):
        for value in ("yes", "0", "false", "on off"):
            self.assertEqual(ac.config_from_environ(good_env(SETUP_PAGE=value))[1], [ac.ERR_A16])
        self.assertEqual(
            ac.config_from_environ(good_env(SETUP_PAGE="no", ORIGIN_CHECK="no"))[1], [ac.ERR_A15, ac.ERR_A16]
        )

    def test_the_paths(self):
        self.assertEqual(ac.SETUP_PATHS, ac.SETUP_GET_PATHS + ac.SETUP_POST_PATHS)
        self.assertEqual(len(set(ac.SETUP_PATHS)), 10)
        for path in ac.SETUP_PATHS:
            self.assertTrue(path == "/setup" or path.startswith("/setup/"), path)
            # No id in a path: Caddy answers 410 to a first segment of 32+ token characters.
            self.assertTrue(all(len(part) < 32 for part in path.split("/")), path)


if __name__ == "__main__":
    unittest.main()
