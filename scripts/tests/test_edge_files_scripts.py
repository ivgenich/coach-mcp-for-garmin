"""Edge files' checks: scripts/deploy.sh, its new owner secret, scripts/test-connector.sh, shell syntax,
.env.example and the deploy templates.
"""

from __future__ import annotations

import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest

# The support module sits beside this file: found also when the file is run by path (ci-local.sh --changed).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_edge_files_support import (
    COMPOSE,
    DEPLOY,
    ENV_EXAMPLE,
    EXT,
    ROOT,
    code_lines,
    read,
    shell_function,
)

CONNECTOR = os.path.join(ROOT, "scripts", "test-connector.sh")

BASH = shutil.which("bash") or "/bin/bash"
# The OWNER_SECRET alphabet: no 0, 1, i, l or o.
ALPHABET = "23456789abcdefghjkmnpqrstuvwxyz"
SECRET_SHAPE = re.compile(r"[2-9a-hjkmnp-z]{5}(?:-[2-9a-hjkmnp-z]{5}){7}")
# The one line of deploy.sh that may expand the new owner secret.
SECRET_PIPE = """printf '%s' "$SECRET" | railway variable set OWNER_SECRET --stdin --skip-deploys --service "$SERVICE" >/dev/null"""


def run_bash(script, *args, path="/usr/bin:/bin", extra_env=None):
    env = {"PATH": path}
    env.update(extra_env or {})
    return subprocess.run([BASH, "-c", script, "bash", *args], env=env, capture_output=True, text=True, timeout=60)


class DeployScript(unittest.TestCase):
    """deploy.sh generates OWNER_SECRET without ever showing it, reads the domain
    before the build and prints the URL Claude must be given."""

    def setUp(self):
        self.text = read(DEPLOY)
        self.code = code_lines(self.text)

    def index(self, pattern):
        return next(i for i, line in enumerate(self.code) if re.search(pattern, line))

    def test_owner_secret_goes_to_railway_on_stdin_only(self):
        stripped = [line.strip() for line in self.code]
        made = next(i for i, line in enumerate(stripped) if 'SECRET="$(new_owner_secret)"' in line)
        pipe = stripped.index(SECRET_PIPE)
        self.assertLess(made, pipe)
        self.assertLessEqual(pipe - made, 4)  # only the "could not generate" branch in between
        self.assertEqual(stripped[pipe + 1], 'SECRET=""')
        self.assertIn(
            "OWNER_SECRET set (not shown). See it with: railway variable list --kv | grep ^OWNER_SECRET=", self.text
        )

    def test_the_owner_secret_is_never_printed(self):
        expansion = re.compile(r"\$\{?(?:SECRET|OWNER_SECRET)\b")
        for line in self.code:
            if expansion.search(line):
                self.assertEqual(line.strip(), SECRET_PIPE)
        # The generator prints the secret, so its output is only ever captured.
        calls = [line for line in self.code if "new_owner_secret" in line and "()" not in line]
        self.assertTrue(calls)
        for line in calls:
            self.assertRegex(line, r'SECRET="\$\(new_owner_secret\)"')
        for line in self.code:  # no heredoc that expands variables
            if "<<" in line and "<<<" not in line:
                self.assertRegex(line, r"<<-?'[A-Z]+'")

    def test_no_url_token_form_in_the_output(self):
        for line in self.code:
            with self.subTest(line=line.strip()):
                self.assertNotRegex(line, r"\$\{?TOKEN\}?/mcp")
                if "<token>/mcp" in line:  # only the notice that it is gone
                    self.assertIn("is gone (410)", line)

    def test_bearer_token_only_on_request(self):
        mint = self.index(r"openssl rand")
        self.assertRegex(self.code[mint - 1], r"^if \[\[ \$ROTATE_TOKEN == true \]\]; then$")
        self.assertIn("--rotate-token) ROTATE_TOKEN=true ;;", self.text)
        self.assertIn("--rotate-secret) ROTATE_SECRET=true ;;", self.text)

    def test_domain_step_runs_before_the_build(self):
        build = self.index(r"^\s*railway up\b")
        self.assertLess(self.index(r'^say "Public domain"'), build)
        self.assertLess(self.index(r"railway domain --service \"\$SERVICE\" --json 2>&1"), build)
        self.assertLess(self.index(r"PUBLIC_URL on Railway must be"), build)
        self.assertIn(
            "create one in the dashboard (Settings > Networking > Generate Domain) or set PUBLIC_URL, "
            "then re-run. Nothing was deployed.",
            self.text,
        )

    def test_public_url_wins_in_the_done_section(self):
        done = "\n".join(self.code[self.index(r'^say "Done"') :])
        branch = done.index("if [[ -n $PUBLIC_URL ]]; then")
        self.assertLess(branch, done.index('echo "  Service URL    : $PUBLIC_URL '))
        self.assertLess(branch, done.index('echo "  Connector URL  : $PUBLIC_URL/mcp"'))
        self.assertLess(
            done.index('echo "  Connector URL  : $PUBLIC_URL/mcp"'),
            done.index('echo "  Connector URL  : https://$DOMAIN/mcp"'),
        )
        self.assertIn("with no trailing slash", done)
        # PUBLIC_URL is checked and normalized in the settings step, before anything changes.
        check = self.index(r'if ! PUBLIC_URL="\$\(public_origin "\$PUBLIC_URL"\)"; then')
        self.assertLess(check, self.index(r"railway variable set"))
        self.assertLess(check, self.index(r"^\s*railway up\b"))

    def public_origin(self, url):
        result = run_bash(shell_function(self.text, "public_origin") + 'public_origin "$1"\n', url)
        return result.stdout.rstrip("\n") if result.returncode == 0 else None

    def test_public_url_is_printed_the_way_the_server_normalizes_it(self):
        for given, wanted in (
            ("https://Coach.Example.com/", "https://coach.example.com"),
            ("HTTPS://coach.example.com:443", "https://coach.example.com"),
            (" https://coach.example.com:8443/ ", "https://coach.example.com:8443"),
            ("https://your-app.up.railway.app", "https://your-app.up.railway.app"),
            ("https://[2001:db8::1]", "https://[2001:db8::1]"),
        ):
            with self.subTest(given=given):
                self.assertEqual(self.public_origin(given), wanted)

    def test_public_url_must_be_an_https_origin(self):
        for url in (
            "http://coach.example.com",
            "https://coach.example.com/mcp",
            "https://coach.example.com//",
            "https://user@coach.example.com",
            "https://coach.example.com?x=1",
            "https://coach.example.com#x",
            "coach.example.com",
            "https://",
            "https://a b.example",
        ):
            with self.subTest(url=url):
                self.assertIsNone(self.public_origin(url))

    def test_public_origin_agrees_with_the_server(self):
        """deploy.sh prints PUBLIC_URL + /mcp as the connector URL, and Claude
        needs it to equal the server's resource, so both read PUBLIC_URL alike."""
        import secrets
        import sys

        sys.path.insert(0, EXT)
        try:
            import auth_config
        finally:
            sys.path.remove(EXT)
        for url in (
            "https://coach.example.com",
            "https://Coach.Example.com/",
            "HTTPS://coach.example.com:443",
            " https://coach.example.com:8443 ",
            "https://[2001:db8::1]",
            "http://coach.example.com",
            "https://coach.example.com/mcp",
            "https://coach.example.com//",
            "https://u@coach.example.com",
            "https://coach.example.com?x",
            "https://coach.example.com#x",
            "coach.example.com",
        ):
            environ = {
                "GARMIN_MCP_TRANSPORT": "streamable-http",
                "RAILWAY_PROJECT_ID": "test",
                "PUBLIC_URL": url,
                "OWNER_SECRET": "TEST-ONLY-" + secrets.token_urlsafe(24),
            }
            config, errors = auth_config.config_from_environ(environ)
            with self.subTest(url=url):
                self.assertEqual(self.public_origin(url), config.public_url if config else None, errors)

    # DEPLOY N5 and N6 (deploy.sh half): the Garmin key, GARMIN_AUTH and the health check.
    GARMIN_KEY_LINES = (
        'GARMIN_KEY="${GARMIN_KEY#"${GARMIN_KEY%%[![:space:]]*}"}"',
        'GARMIN_KEY="${GARMIN_KEY%"${GARMIN_KEY##*[![:space:]]}"}"',
        "if [[ -z $GARMIN_KEY || $GARMIN_KEY =~ [[:space:]] || ${#GARMIN_KEY} -gt 512 ]]; then",
        "printf '%s' \"$GARMIN_KEY\" | railway variable set GARMIN_PERSONAL_API_KEY --stdin --skip-deploys "
        '--service "$SERVICE" >/dev/null',
        # The too-short check reads only the key's length.
        "if [[ ${#GARMIN_KEY} -lt 20 ]]; then",
        "KEY_LEN=${#GARMIN_KEY}",
    )

    def railway_set_lines(self):
        """Code lines that run `railway variable set` (not a hint inside a message)."""
        return [line.strip() for line in self.code if re.search(r"(?:^|\|)\s*railway variable set\b", line.strip())]

    def test_the_garmin_key_is_only_trimmed_checked_and_piped(self):
        stripped = [line.strip() for line in self.code]
        expanding = [line for line in stripped if re.search(r"\$\{?#?GARMIN_KEY\b", line)]
        self.assertTrue(expanding)
        for line in expanding:
            with self.subTest(line=line):
                self.assertIn(line, self.GARMIN_KEY_LINES)
        pipe = stripped.index(self.GARMIN_KEY_LINES[3])
        self.assertEqual(stripped[pipe + 1], 'GARMIN_KEY=""')
        (read_line,) = [line for line in stripped if re.search(r"\bread\b.*\bGARMIN_KEY\b", line)]
        self.assertIn("read -rsp", read_line)
        self.assertIn("--set-garmin-key) SET_GARMIN_KEY=true ;;", self.text)

    def test_garmin_auth_is_checked_before_anything_changes(self):
        check = self.index(r"^\s*if \[\[ -z \$AUTH_MODE \]\]; then$")
        first_set = next(
            i for i, line in enumerate(self.code) if re.search(r"(?:^|\|)\s*railway variable set\b", line.strip())
        )
        self.assertLess(check, first_set)
        self.assertLess(check, self.index(r"^\s*railway up\b"))
        self.assertIn("GARMIN_AUTH=full does not use GARMIN_PERSONAL_API_KEY", self.text)

    def test_sets_exactly_the_variables_a_user_chooses(self):
        names = set()
        for line in self.railway_set_lines():
            match = re.search(r"railway variable set (?:--skip-deploys )?\"?([A-Z][A-Z0-9_]*)", line)
            self.assertIsNotNone(match, line)
            names.add(match.group(1))
        self.assertEqual(
            names, {"GARMIN_AUTH", "REPORT_TZ", "GARMIN_PERSONAL_API_KEY", "OWNER_SECRET", "MCP_BEARER_TOKEN"}
        )

    def test_health_check_is_healthz_never_readyz(self):
        self.assertIn("deploy.healthcheckPath /healthz", self.text)
        for line in self.code:
            if re.search(r"\brailway\b", line):
                with self.subTest(line=line.strip()):
                    self.assertNotIn("/readyz", line)


class NewOwnerSecret(unittest.TestCase):
    """new_owner_secret, run on its own (deploy.sh never runs here)."""

    def setUp(self):
        self.function = shell_function(read(DEPLOY), "new_owner_secret")

    def run_function(self, head_output=None, strict=True):
        """Run it like deploy.sh does (strict: set -euo pipefail). With
        head_output, a stub `head` prints that text instead of random bytes and
        counts its calls."""
        script = ("set -euo pipefail\n" if strict else "") + self.function + "new_owner_secret\n"
        if head_output is None:
            return run_bash(script), None
        tmp = tempfile.TemporaryDirectory(prefix="owner-secret-")
        self.addCleanup(tmp.cleanup)
        calls = os.path.join(tmp.name, "calls")
        stub = os.path.join(tmp.name, "head")
        with open(stub, "w", encoding="utf-8") as f:
            f.write('#!/bin/sh\necho x >>"$CALLS"\nprintf \'%s\' "$STUB_OUTPUT"\n')
        os.chmod(stub, 0o755)
        result = run_bash(
            script, path=tmp.name + ":/usr/bin:/bin", extra_env={"CALLS": calls, "STUB_OUTPUT": head_output}
        )
        with open(calls, encoding="utf-8") as f:
            return result, len(f.read().split())

    def test_no_railway_call_inside(self):
        self.assertNotIn("railway", self.function)

    def test_shape_and_strength(self):
        outputs = []
        for strict in (True, False):
            result, _ = self.run_function(strict=strict)
            self.assertEqual((result.returncode, result.stderr), (0, ""))
            value = result.stdout.rstrip("\n")
            # Never show the value itself, only its length.
            self.assertTrue(
                SECRET_SHAPE.fullmatch(value), "not 8 groups of 5 from the alphabet (length %d)" % len(value)
            )
            self.assertEqual(len(value), 47)
            self.assertGreaterEqual(len(set(value.replace("-", ""))), 12)
            # S6 (1.4.1): never the warning a guessable OWNER_SECRET gets.
            import auth_config

            self.assertGreaterEqual(auth_config.bearer_pieces(value), auth_config.STATIC_BEARER_MIN_PIECES)
            outputs.append(value)
        self.assertNotEqual(outputs[0], outputs[1], "two runs gave the same secret")

    def test_setup_sh_makes_a_secret_of_the_same_length_and_shape(self):
        """setup.sh (Docker) and deploy.sh (Railway) each keep their own new_owner_secret; an OWNER_SECRET is
        as strong from either (review R8: deploy.sh made 30 characters, setup.sh 40)."""
        setup = shell_function(read(os.path.join(ROOT, "scripts", "setup.sh")), "new_owner_secret")
        for text in (self.function, setup):
            self.assertEqual(re.findall(r'raw="\$\{raw:0:(\d+)\}"', text), ["40"])
            self.assertEqual(re.findall(r"\$\{#raw\} -eq (\d+)", text), ["40"])
            self.assertEqual(len(re.findall(r'"\$\{raw:\d+:5\}"', text)), 8)
            self.assertEqual(text.count("%s"), 8)
            self.assertIn("-ge 12", text)
        result = run_bash("set -euo pipefail\nALPHABET='%s'\n%snew_owner_secret\n" % (ALPHABET, setup))
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertTrue(SECRET_SHAPE.fullmatch(result.stdout.rstrip("\n")), "setup.sh: not 8 groups of 5")

    def test_keeps_only_the_alphabet_in_order(self):
        noise = "0O1lIioL \n" + "".join(chr(c) for c in range(33, 127) if chr(c) not in ALPHABET)
        result, calls = self.run_function(noise + ALPHABET * 3)
        self.assertEqual((result.returncode, calls), (0, 1))
        self.assertEqual(result.stdout, "23456-789ab-cdefg-hjkmn-pqrst-uvwxy-z2345-6789a\n")

    def test_twelve_different_characters_are_enough(self):
        result, calls = self.run_function(ALPHABET[:12] * 400)
        self.assertEqual((result.returncode, calls), (0, 1))
        self.assertEqual(len(set(result.stdout.strip().replace("-", ""))), 12)

    def test_retries_five_times_then_fails(self):
        for name, output in (
            ("eleven different characters", ALPHABET[:11] * 400),
            ("too short", (ALPHABET * 2)[:39]),
            ("nothing", ""),
        ):
            with self.subTest(name):
                result, calls = self.run_function(output)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
                self.assertEqual(calls, 5)


class ConnectorScript(unittest.TestCase):
    """test-connector.sh checks what Claude's sign-in starts with, and has no
    URL-token mode and no prompt."""

    def setUp(self):
        self.text = read(CONNECTOR)
        self.code = "\n".join(code_lines(self.text))

    def test_no_url_mode_and_no_prompt(self):
        self.assertNotRegex(self.code, r"\bread\b")
        self.assertNotRegex(self.code, r"\$\{?TOKEN\}?/mcp")
        self.assertNotIn("-K -", self.code)  # the removed mode fed the token URL to curl as a config file

    def test_checks_the_sign_in_discovery(self):
        for needle in (
            'want="resource_metadata=\\"$BASE/.well-known/oauth-protected-resource/mcp\\""',
            '"$BASE/.well-known/oauth-protected-resource/mcp")',
            'json_has "$body" resource "$BASE/mcp"',
            '"$BASE/.well-known/oauth-authorization-server")',
            'json_has "$body" issuer "$BASE"',
            '"registration_endpoint"',
            'echo "SKIP: MCP_BEARER_TOKEN not set (optional)"',
            "code=$(printf 'Authorization: Bearer %s\\n' \"$TOKEN\" | curl ",
            "\"$BASE/$(printf '%064d' 0)/mcp\"",
            'if [ "$code" = "410" ]',
            "python3 scripts/test-signin.py --live --base $BASE",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, self.code)

    def test_no_here_string_carries_the_token(self):
        # bash 3.2 (macOS) writes here-string text to a temporary file, so the
        # token reaches curl through a pipe. A command continued with "\" counts
        # as one line.
        commands = self.code.replace("\\\n", " ").splitlines()
        with_token = [line for line in commands if "TOKEN" in line]
        self.assertTrue(with_token)
        for line in with_token:
            with self.subTest(line=line.strip()):
                self.assertNotIn("<<<", line)
                self.assertNotRegex(line, r"<<-?\s*['\"]?[A-Z]")  # no heredoc either

    def test_static_bearer_reaches_curl_on_stdin_only(self):
        # The script against a stand-in curl that logs its arguments and stdin
        # (the header file) and answers 200 with an InitializeResult only when
        # the headers come from stdin.
        token = "TEST-ONLY-" + secrets.token_hex(16)
        with tempfile.TemporaryDirectory(prefix="connector-") as tmp:
            curl = os.path.join(tmp, "curl")
            with open(curl, "w", encoding="utf-8") as f:
                f.write(
                    "#!/usr/bin/env bash\n"
                    'printf "%s\\n" "$*" >>"$CURL_ARGS"\n'
                    'out=/dev/null; prev=""\n'
                    'for a in "$@"; do [ "$prev" = -o ] && out="$a"; prev="$a"; done\n'
                    'case " $* " in\n'
                    '  *" -H @- "*) cat >>"$CURL_STDIN"\n'
                    '    printf \'{"result":{"protocolVersion":"x","serverInfo":{}}}\' >"$out"; printf 200 ;;\n'
                    "  *) printf 000 ;;\n"
                    "esac\n"
                )
            os.chmod(curl, 0o755)
            args, stdin = os.path.join(tmp, "args"), os.path.join(tmp, "stdin")
            result = run_bash(
                'bash "$1" "$2"',
                CONNECTOR,
                "https://coach.example.com",
                path=tmp + ":/usr/bin:/bin",
                extra_env={"MCP_BEARER_TOKEN": token, "CURL_ARGS": args, "CURL_STDIN": stdin},
            )
            self.assertIn("PASS: Static bearer (Authorization: Bearer) returned an InitializeResult", result.stdout)
            self.assertNotIn(token, read(args), "the token is on a curl command line")
            self.assertEqual(read(stdin), "Authorization: Bearer " + token + "\n")

    def test_json_match_is_exact_and_whitespace_tolerant(self):
        helpers = "".join(
            line + "\n" for line in self.text.splitlines() if line.startswith(("re_escape() ", "json_has() "))
        )
        self.assertEqual(len(helpers.splitlines()), 2)
        with tempfile.TemporaryDirectory(prefix="json-has-") as tmp:
            doc = os.path.join(tmp, "doc.json")
            for body, value, ok in (
                ('{"resource":"http://127.0.0.1:8080/mcp"}', "http://127.0.0.1:8080/mcp", True),
                ('{ "resource" :\n "http://[::1]:8080/mcp" }', "http://[::1]:8080/mcp", True),
                ('{"resource":"http://127x0x0x1:8080/mcp"}', "http://127.0.0.1:8080/mcp", False),
                ('{"resource":"http://127.0.0.1:8080/mcp/x"}', "http://127.0.0.1:8080/mcp", False),
                ('{"resource":"https://a.example/mcp"}', "https://a.example", False),
            ):
                with self.subTest(body=body, value=value):
                    with open(doc, "w", encoding="utf-8") as f:
                        f.write(body)
                    result = run_bash(helpers + 'json_has "$1" resource "$2"\n', doc, value)
                    self.assertEqual(result.returncode == 0, ok)


class ShellSyntax(unittest.TestCase):
    def test_bash_parses_both_scripts(self):
        for path in (DEPLOY, CONNECTOR):
            with self.subTest(path=os.path.basename(path)):
                result = subprocess.run([BASH, "-n", path], capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stderr)


class EnvExample(unittest.TestCase):
    def test_owner_secret_and_the_optional_sign_in_settings(self):
        text = read(ENV_EXAMPLE)
        self.assertRegex(text, r"(?m)^OWNER_SECRET=\S+$")
        self.assertNotRegex(text, r"(?m)^\s*MCP_BEARER_TOKEN=")
        for name in ("PUBLIC_URL", "MCP_BEARER_TOKEN", "AUTH_DB", "ALLOWED_REDIRECT_URIS"):
            with self.subTest(name=name):
                self.assertRegex(text, r"(?m)^# %s=" % name)
        # Required, with no default: an example value would start the server on a wrong zone or mode.
        self.assertRegex(text, r"(?m)^REPORT_TZ=$")
        self.assertRegex(text, r"(?m)^GARMIN_AUTH=$")

    def test_the_garmin_key_is_only_a_commented_placeholder(self):
        text = read(ENV_EXAMPLE)
        self.assertRegex(text, r"(?m)^# GARMIN_PERSONAL_API_KEY=$")
        self.assertNotRegex(text, r"(?m)^\s*GARMIN_PERSONAL_API_KEY=")
        # Refused (the base URL) or internal (the token cache): never offered as a setting.
        for name in ("GARMIN_PERSONAL_API_BASE_URL", "GARMIN_KEY_TOKEN_CACHE"):
            with self.subTest(name=name):
                self.assertNotIn(name, text)


class DeployTemplates(unittest.TestCase):
    """render.yaml, fly.toml and deploy/coolify/compose.yaml: what each platform needs right (the forbidden
    settings and the image tag are scripts/release-check.py's R12)."""

    def code(self, rel):
        return [line.strip() for line in code_lines(read(os.path.join(ROOT, rel)))]

    def test_render(self):
        code = self.code("render.yaml")
        for needed in (
            "runtime: image",
            "healthCheckPath: /healthz",
            "numInstances: 1",
            'autoDeployTrigger: "off"',
            "mountPath: /data",
            "- key: OWNER_SECRET",
            "generateValue: true",
            "- key: REPORT_TZ",
            "sync: false",
            "- key: PORT",
            'value: "8080"',
        ):
            with self.subTest(needed=needed):
                self.assertIn(needed, code)
        for absent in ("PUBLIC_URL", "previews", "readyz", "autoDeploy:"):
            with self.subTest(absent=absent):
                self.assertNotIn(absent, "\n".join(code))

    def test_fly(self):
        code = self.code("fly.toml")
        for needed in (
            "internal_port = 8080",
            "force_https = true",
            'auto_stop_machines = "off"',
            "min_machines_running = 1",
            'path = "/healthz"',
            'destination = "/data"',
            'PORT = "8080"',
        ):
            with self.subTest(needed=needed):
                self.assertIn(needed, code)
        for absent in ("PUBLIC_URL", "OWNER_SECRET", "app =", "readyz"):
            with self.subTest(absent=absent):
                self.assertNotIn(absent, "\n".join(code))
        try:
            import tomllib
        except ImportError:  # Python 3.10: the text checks above stand
            return
        with open(os.path.join(ROOT, "fly.toml"), "rb") as f:
            config = tomllib.load(f)
        self.assertEqual(config["mounts"]["destination"], "/data")
        self.assertEqual([c["path"] for c in config["http_service"]["checks"]], ["/healthz"])

    def test_coolify(self):
        code = self.code("deploy/coolify/compose.yaml")
        for needed in (
            "PUBLIC_URL: ${SERVICE_URL_APP_8080}",
            "OWNER_SECRET: ${SERVICE_PASSWORD_64_OWNERSECRET}",
            "REPORT_TZ: ${REPORT_TZ:?}",
            'PORT: "8080"',
            "EDGE_CLIENT_IP_HEADER: X-Real-IP",
            "- coach-data:/data",
            "- no-new-privileges:true",
            "cap_drop: [ALL]",
        ):
            with self.subTest(needed=needed):
                self.assertIn(needed, code)
        # The same capabilities and health check as compose.yaml's app.
        compose = [line.strip() for line in code_lines(read(COMPOSE))]
        for line in code:
            if line.startswith(("cap_add:", "test: [")):
                with self.subTest(line=line):
                    self.assertIn(line, compose)
        self.assertNotIn("ports:", code)


if __name__ == "__main__":
    unittest.main()
