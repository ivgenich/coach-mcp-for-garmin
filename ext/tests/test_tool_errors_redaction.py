"""Tests for tool_errors.redact, the header and key forms added in 1.4.5 (review 1.4.5, B3) and 1.4.10, and for
redact_internal, the quoted values and numbers it hides since 1.4.10. The other
patterns' tests are in test_tool_errors.py (Redact, RegisterSecret), which is at its size limit. Stdlib only:

    cd ext && python3 -m unittest discover -s tests -t tests -p test_tool_errors_redaction.py -v
"""

import base64
import secrets
import time
import unittest

import tool_errors as te


class BasicAndKeyForms(unittest.TestCase):
    def test_a_basic_header_and_the_other_key_names_are_hidden(self):
        basic = base64.b64encode(("user:" + secrets.token_hex(6)).encode()).decode()
        key = secrets.token_hex(16)
        word = "w0rd" + secrets.token_hex(4)
        cases = (
            (f"Authorization: Basic {basic}", "Authorization: Basic <redacted>"),
            (f"authorization: basic   {basic}, next", "authorization: basic <redacted>, next"),
            (f"Authorization=Basic%20{basic}&x=1", "Authorization=Basic <redacted>&x=1"),
            (f"{{'Authorization': 'Basic {basic}'}}", "{'Authorization': 'Basic <redacted>'}"),
            (f'{{\\"Authorization\\": \\"Basic {basic}\\"}}', '{\\"Authorization\\": \\"Basic <redacted>"}'),
            (f"{{'Authorization': b'Basic {basic}'}}", "{'Authorization': b'Basic <redacted>'}"),
            (f"HTTP_AUTHORIZATION: Basic {basic}", "HTTP_AUTHORIZATION: Basic <redacted>"),
            (f"('Authorization', 'Basic {basic}')", "('Authorization', 'Basic <redacted>')"),
            (f"(b'authorization', b'Basic {basic}')", "(b'authorization', b'Basic <redacted>')"),
            (f"cannot reach postgresql://u:{word}@db/x", "cannot reach postgresql://u:<redacted>@db/x"),
            (f"x-api-key: {key}", "x-api-key: <redacted>"),
            (f"X-Api-Key={key}&x=1", "X-Api-Key=<redacted>&x=1"),
            (f"pwd={word}", "pwd=<redacted>"),
            (f"passwd: {word}", "passwd: <redacted>"),
            (f'{{"db_passwd": "{word}"}}', '{"db_passwd": "<redacted>"}'),
        )
        for raw, want in cases:
            with self.subTest(want):
                self.assertEqual(te.redact(raw), want)
                self.assertEqual(te.redact(want), want)

    def test_ordinary_text_stays(self):
        for text in (
            "Basic authentication failed",
            "Authorization: Basic",
            "authorization failed: basic plan only",
            "authorization, basic plan only",
            "the basic week: 3 runs, pace 5:30/km, key session on Tuesday",
            "key workout: 6x800 m at threshold; long run = 24 km",
            "api key missing",
            "see https://example.org:8443/health at 07:30",
            "activity type: run, HR zone: 2, power: 210 W, cadence=172",
            "TypeError: unsupported operand type(s) for +: 'int' and 'str'",
        ):
            with self.subTest(text):
                self.assertEqual(te.redact(text), text)


class InternalErrorText(unittest.TestCase):
    """redact_internal(): values the first form (1.4.1) left readable."""

    def hidden(self, text, *names, limits=(60, 500, 2000)):
        for limit in limits:
            with self.subTest(text=str(text)[:60], limit=limit):
                line = te.redact_internal(text, limit)
                self.assertLessEqual(len(line), limit)
                for name in names:
                    self.assertNotIn(name, line)

    def test_a_cut_literal_with_quotes_inside_is_hidden_from_its_start(self):
        for value in ("Dana Cohen easy run ", "Dana Cohen's run ", 'Dana Cohen\'s "easy" run '):
            self.hidden("could not convert string to float: " + repr(value + "easy pace " * 1500), "Dana", "Cohen")

    def test_a_literal_python_cut_itself_is_hidden(self):
        for value in ("Knee pain with Dana. ", "Dana's knee pain. ", 'Dana\'s "tempo", knee pain. '):
            for text in (value, value * 20):
                try:
                    int(text)
                except ValueError as exc:
                    self.hidden(exc, "Dana", "nee pain")
                    self.assertTrue(te.redact_internal(exc).startswith("invalid literal for int() with base 10: '"))

    def test_an_apostrophe_in_the_message_opens_no_literal(self):
        for text, want in (
            ("Can't convert value: 'Dana Cohen'", "Can't convert value: '…'"),
            ("the athletes' name 'Dana Cohen' isn't known", "the athletes' name '…' isn't known"),
            ("unknown name 'Dana's run' here", "unknown name '…' here"),
            ("bad value b'Dana' here", "bad value b'…' here"),
        ):
            with self.subTest(text):
                self.assertEqual(te.redact_internal(text), want)

    def test_a_number_before_a_full_stop_or_after_an_underscore(self):
        for text, want in (
            ("no profile 12345678.", "no profile …."),
            ("near 32.0853. Try again", "near …. Try again"),
            ("near 32.0853, 34.7818", "near …, …"),
            ("activity_12345678 is gone", "activity_… is gone"),
            ("id 12345678.0 and 12345.67891", "id … and …"),
            ("took 12.345 s, 123456 bytes, v1.2.3", "took 12.345 s, 123456 bytes, v1.2.3"),
        ):
            with self.subTest(text):
                self.assertEqual(te.redact_internal(text), want)

    def test_many_quotes_take_linear_time(self):
        for piece in ("'a ", "'a'b", '"', "\\'", "b'", "1.", "1234567a"):
            started = time.monotonic()
            te.redact_internal(piece * 100_000, 100_000)
            with self.subTest(piece):
                self.assertLess(time.monotonic() - started, 5.0)


if __name__ == "__main__":
    unittest.main()
