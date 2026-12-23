"""scripts/setup.sh while the server retries a Garmin login that got no answer (ext/login_retry.py): it must not send
the owner to log in. In the sandbox of test_setup_script.py, which is at its size limit. No network."""

import os
import unittest

import test_setup_script as base


class GarminRetry(unittest.TestCase):
    def setUp(self):
        self.box = base.Sandbox()
        self.addCleanup(self.box.close)

    def test_the_install_and_the_check_ask_for_no_login(self):
        answers = {
            "SETUP_NONINTERACTIVE": "1",
            "SETUP_HOST": base.HOST,
            "SETUP_AUTH": "full",
            "SETUP_TZ": "Europe/London",
            "SETUP_TUNNEL_TOKEN": base.fake_token(),
            "FAKE_READYZ": "503 retrying",
        }
        for args in ((), ("--check",)):
            with self.subTest(args):
                rc, out, log = self.box.run(answers, args=args)
                self.assertIn("Garmin did not answer when the server started", out)
                self.assertIn("again by itself", out)
                self.assertNotIn("garmin-mcp-auth --token-path", out)
                self.assertNotIn("garmin-mcp-auth", log)

    def test_the_check_from_outside_expects_a_server_that_is_not_ready(self):
        answers = {
            "SETUP_NONINTERACTIVE": "1",
            "SETUP_HOST": base.HOST,
            "SETUP_AUTH": "full",
            "SETUP_TZ": "Europe/London",
            "SETUP_TUNNEL_TOKEN": base.fake_token(),
        }
        self.box.run(answers)
        connector = self.box.path("scripts", "test-connector.sh")
        with open(connector, "w", encoding="utf-8") as f:
            f.write('#!/bin/sh\necho "test-connector $*" >>"$FAKE_LOG"\n')
        os.chmod(connector, 0o755)
        log = self.box.run({"FAKE_CURL_OK": "1", "FAKE_READYZ": "503 retrying"}, args=("--check",))[2]
        self.assertIn("test-connector --expect-unready https://", log)


if __name__ == "__main__":
    unittest.main()
