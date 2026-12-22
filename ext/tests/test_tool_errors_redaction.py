"""Tests for tool_errors.redact: the header and key forms added in 1.4.5 (review 1.4.5, B3). The other
patterns' tests are in test_tool_errors.py (Redact, RegisterSecret), which is at its size limit. Stdlib only:

    cd ext && python3 -m unittest discover -s tests -t tests -p test_tool_errors_redaction.py -v
"""

import base64
import secrets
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
            "the basic week: 3 runs, pace 5:30/km, key session on Tuesday",
            "key workout: 6x800 m at threshold; long run = 24 km",
            "api key missing",
            "see https://example.org:8443/health at 07:30",
            "activity type: run, HR zone: 2, power: 210 W, cadence=172",
            "TypeError: unsupported operand type(s) for +: 'int' and 'str'",
        ):
            with self.subTest(text):
                self.assertEqual(te.redact(text), text)


if __name__ == "__main__":
    unittest.main()
