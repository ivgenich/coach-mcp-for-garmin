"""scripts/test-connector.sh on a server that tries its Garmin login again (ext/login_retry.py): wait, do not log in.
On test_script_flags.py's loopback stub, whose module is at its size limit. No network."""

import shutil
import unittest

import test_script_flags as base

RETRYING = b'{"status":"failed","garmin_login":"retrying"}'
REFUSED = b'{"status":"failed"}'


class Stub(base.Stub):
    body = REFUSED

    def do_GET(self):
        if self.path == "/readyz":
            self.answer(503, self.body)
        else:
            super().do_GET()


@unittest.skipUnless(shutil.which("bash") and shutil.which("curl"), "needs bash and curl on PATH")
class Retrying(unittest.TestCase):
    def run_it(self, body, *args):
        server = base.ThreadingHTTPServer(("127.0.0.1", 0), type("BodyStub", (Stub,), {"body": body}))
        thread = base.threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}"
            return base.ConnectorExpectUnready.run_script(self, *args, url)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(5)

    def test_it_says_to_wait_and_still_fails(self):
        result = self.run_it(RETRYING)
        self.assertEqual(result.returncode, 1)
        self.assertIn("FAIL: GET /readyz returned 503: Garmin did not answer the server's login", result.stdout)
        self.assertIn("do not log in again", result.stdout)
        self.assertNotIn("garmin-mcp-auth", result.stdout)

    def test_a_refused_login_still_asks_for_one(self):
        result = self.run_it(REFUSED)
        self.assertEqual(result.returncode, 1)
        self.assertIn("garmin-mcp-auth", result.stdout)
        self.assertNotIn("do not log in again", result.stdout)

    def test_expect_unready_passes_and_names_the_cause(self):
        result = self.run_it(RETRYING, "--expect-unready")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("no Garmin login yet", result.stdout)
        self.assertIn("no Garmin login yet", self.run_it(REFUSED, "--expect-unready").stdout)


if __name__ == "__main__":
    unittest.main()
