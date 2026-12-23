"""scripts/setup.sh while the server retries a Garmin login that got no answer (ext/login_retry.py): it must not send
the owner to log in. In the sandbox of test_setup_script.py, which is at its size limit. No network."""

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


if __name__ == "__main__":
    unittest.main()
