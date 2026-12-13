"""Edge files' checks: what the docs say (pins, banned texts, agreement with the config files, paths) and
CHANGELOG.md.
"""

from __future__ import annotations

import ast
import glob
import os
import re
import sys
import unicodedata
import unittest

# The support module sits beside this file: found also when the file is run by path (ci-local.sh --changed).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_edge_files_support import (
    ext_modules,
    CHANGELOG,
    DEPLOY,
    DOCS_DIR,
    ENV_EXAMPLE,
    EXT,
    EXT_README,
    README,
    ROOT,
    SECURITY_MD,
    doc,
    doc_files,
    flat,
    paragraphs,
    read,
    rel,
    section,
)

CONSTRAINTS = os.path.join(ROOT, "constraints.txt")
VERSION_PY = os.path.join(EXT, "version.py")
KEY_MODE_PY = os.path.join(EXT, "key_mode.py")
TOOLS_FULL = os.path.join(ROOT, "config", "enabled-tools.txt")
TOOLS_KEY = os.path.join(ROOT, "config", "enabled-tools-key.txt")


def tool_names(path):
    """Tool names of a list file: one per line, '#' starts a comment."""
    names = set()
    for line in read(path).splitlines():
        name = line.split("#", 1)[0].strip()
        if name:
            names.add(name)
    return names


def key_mode_tools():
    """The key-mode list: config/enabled-tools-key.txt, or else KEY_MODE_TOOLS in ext/key_mode.py
    (read with ast, never imported). None when neither exists."""
    if os.path.isfile(TOOLS_KEY):
        return tool_names(TOOLS_KEY)
    if os.path.isfile(KEY_MODE_PY):
        for node in ast.walk(ast.parse(read(KEY_MODE_PY))):
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if any(getattr(target, "id", None) == "KEY_MODE_TOOLS" for target in targets):
                    value = node.value
                    if isinstance(value, ast.Call) and value.args:  # frozenset({...})
                        value = value.args[0]
                    return set(ast.literal_eval(value))
    return None


# T-PIN: the must-keep texts and the file each lives in (whitespace collapsed, case kept).
PINS = {
    README: (
        "Not affiliated with or endorsed by Garmin",
        "`GARMIN_AUTH` is required and has no default",
        "Sign in now",
        "Register automatically",
        "with no trailing slash",
        "On the Free plan you can add one custom connector",
        "only an Owner can add a custom connector",
        "Not medical advice.",
        "What leaves your server.",
        "The server itself calls only Garmin",
        "best-effort basis, with no SLA",
    ),
    doc("connect-claude"): (
        "Sign in now",
        "Register automatically",
        "no trailing slash",
        "Organization settings → Connectors",
        "claude mcp logout garmin",
    ),
    doc("deploy-railway"): ("Never add a variable named `GARMIN_MCP_REF`",),
    # DEPLOY N8: the Docker guide's commands and warnings.
    doc("deploy-docker"): (
        "docker compose exec app garmin-mcp-auth --token-path /data/tokens",
        "http://app:8080",
        "docker compose down --volumes --rmi all",
        "Bot Fight Mode",
        "--loglevel debug",
        "PUBLIC_URL",
    ),
    doc("maintenance"): (
        "Moving from the token-in-URL version",
        "`GARMIN_AUTH` is required (`full` or `key`, no default)",
    ),
    doc("how-it-works"): (
        "X-Forwarded",
        "replaces most links and HTML tags with `[link]` and `[html]`",
        "sends no analytics or telemetry",
        "`/data/garmin-key/token.json`",
    ),
    doc("daily-status"): (
        'The calibration recipe then ends with "calibration failed: no thresholds": '
        "fix the Garmin login and run it again.",
    ),
    doc("tools"): ("Refresh tools list** the same way",),
    doc("troubleshooting"): ("tool error: tool=<name> group=<group>: <original error>",),
    doc("updates"): (
        "Semantic Versioning",
        "`RULES_VERSION`",
        "`get_daily_status`",
        "`get_weekly_status`",
        "`GARMIN_AUTH`",
        "MAJOR",
        "MINOR",
        "PATCH",
        "best-effort basis",
    ),
    SECURITY_MD: ("Report a vulnerability", "not in a public issue", "Never include real tokens", "Out of scope"),
    CHANGELOG: ("`GARMIN_AUTH` is required (`full` or `key`, no default)",),
}
# Lines that must stand on their own.
PIN_LINES = {
    README: ("## One server per person",),
    doc("updates"): ("## The public API",),
    SECURITY_MD: ("## Supported versions", "## Scope"),
}
# Banned texts: texts of the token-only and pre-sign-in versions, the SDK's error text and the
# Railway template placeholder (DEPLOY N8).
BANNED = ("Sign-in is being reworked", "No sign-in", "No sign in", "Request headers", "TEMPLATE_CODE")
MARKER = re.compile(r"TODO\((?:KEY|DEPLOY|LIVE|CI|DOCS)\)")
# CI's text-scan: no control, format, separator, private-use or surrogate character but tab and newline.
HIDDEN_CATEGORIES = ("Cc", "Cf", "Zl", "Zp", "Co", "Cs")


class DocPins(unittest.TestCase):
    def test_pinned_texts(self):
        for path, needles in PINS.items():
            text = flat(read(path)) if os.path.isfile(path) else None
            for needle in needles:
                with self.subTest(file=rel(path), needle=needle):
                    self.assertIsNotNone(text, rel(path) + " is missing")
                    self.assertIn(needle, text)

    def test_pinned_lines(self):
        for path, lines in PIN_LINES.items():
            text = read(path) if os.path.isfile(path) else ""
            for line in lines:
                with self.subTest(file=rel(path), line=line):
                    self.assertRegex(text, r"(?m)^%s$" % re.escape(line))


class DocBans(unittest.TestCase):
    """T-BAN, T-MARK, T-STEP, T-PRIV and CI's text-scan over the doc set."""

    def test_no_text_of_older_versions(self):
        for path in doc_files():
            text = read(path)
            with self.subTest(file=rel(path)):
                for gone in BANNED:
                    self.assertNotIn(gone, text)
                self.assertNotIn("error executing tool", flat(text).lower())
                for paragraph in paragraphs(text):
                    if "<token>/mcp" in paragraph:  # only to say the form is gone
                        self.assertIn("410", paragraph)

    def test_no_todo_marker(self):
        for path in doc_files():
            with self.subTest(file=rel(path)):
                self.assertIsNone(MARKER.search(read(path)))

    def test_no_numbered_step_cross_reference(self):
        # Recipes are exempt: the routine prompts number their own steps.
        for path in [README] + sorted(glob.glob(os.path.join(DOCS_DIR, "*.md"))):
            match = re.search(r"(?i).{0,40}\bstep [0-9]\b", read(path)) if os.path.isfile(path) else None
            with self.subTest(file=rel(path)):
                self.assertIsNone(match, match and match.group(0))

    def test_no_personal_data(self):
        for path in doc_files():
            text = read(path)
            with self.subTest(file=rel(path)):
                for match in re.finditer(r"([A-Za-z0-9<>-]+)\.up\.railway\.app", text):
                    self.assertIn(match.group(1), ("<your-app>", "your-app"))
                for match in re.finditer(r"claude\.ai/(?:code/)?artifact/(\S*)", text):
                    self.assertTrue(match.group(1).startswith("<id>"), "an artifact id: " + match.group(0)[:40])
                for match in re.finditer(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text):
                    self.assertTrue(match.group(0).endswith("@example.com"), "an email address")
                self.assertNotRegex(text, r"/Users/|/home/[a-z]")

    def test_no_hidden_characters(self):
        for path in doc_files():
            for number, line in enumerate(read(path).splitlines(), 1):
                for ch in line:
                    if ch != "\t" and unicodedata.category(ch) in HIDDEN_CATEGORIES:
                        self.fail("%s:%d has U+%04X" % (rel(path), number, ord(ch)))

    def test_key_mode_texts_stay_as_key_mode_words_them(self):
        # KEY's internal cache variable is never offered as a setting, and the docs quote
        # "Personal API" capitalized, as Garmin and key mode's texts do.
        for path in [README] + sorted(glob.glob(os.path.join(DOCS_DIR, "*.md"))):
            with self.subTest(file=rel(path)):
                self.assertNotIn("GARMIN_KEY_TOKEN_CACHE", read(path))
        for path in doc_files():
            with self.subTest(file=rel(path)):
                self.assertNotIn("personal API key", flat(read(path)))


class DocsMatchConfig(unittest.TestCase):
    """The docs agree with the files they describe."""

    def test_rules_headings_carry_rules_version(self):
        for module, page, title, const in (
            ("daily_status/consts.py", "daily-status", "Daily status rules", "RULES_VERSION"),
            ("weekly_status/base.py", "weekly-status", "Weekly status rules", "RULES_VERSION"),
            ("plan_engine/__init__.py", "training-plan", "Plan rules", "RULES_VERSION"),
            ("plan_review/rules.py", "training-plan", "Plan review rules", "REVIEW_RULES_VERSION"),
            ("analyze_activity/rules.py", "analyze-activity", "Analysis rules", "ANALYSIS_RULES_VERSION"),
        ):
            match = re.search(r"(?m)^%s = (\d+)$" % const, read(os.path.join(EXT, module)))
            with self.subTest(page=page):
                self.assertIsNotNone(match, module + " has no RULES_VERSION line")
                self.assertRegex(read(doc(page)), r"(?m)^## %s v%s$" % (title, match.group(1)))

    def test_tools_table_equals_the_tool_lists(self):
        text = section(read(doc("tools")), "## Tools in each mode")
        self.assertIsNotNone(text, "docs/tools.md has no '## Tools in each mode'")
        rows = re.findall(r"(?m)^\| `([a-z0-9_]+)` \| [^|\n]+ \| (yes|no) \| (yes|no) \|$", text)
        names = [row[0] for row in rows]
        self.assertEqual(len(names), len(set(names)), "a tool has two rows")
        full, key = tool_names(TOOLS_FULL), key_mode_tools()
        self.assertIsNotNone(key, "no key-mode list: config/enabled-tools-key.txt or KEY_MODE_TOOLS in ext/key_mode.py")
        self.assertEqual({row[0] for row in rows if row[1] == "yes"}, full)
        self.assertEqual({row[0] for row in rows if row[2] == "yes"}, key)
        self.assertEqual(set(names), full | key)
        # The mode texts name VO2max exactly when key mode has get_vo2max_trend (KEY Q4).
        for path, start in ((README, "| `key` |"), (doc("garmin-login"), "| Tools |")):
            found = [line for line in read(path).splitlines() if line.strip().startswith(start)]
            with self.subTest(file=rel(path), row=start):
                self.assertEqual(len(found), 1)
                self.assertEqual("VO2max" in found[0], "get_vo2max_trend" in key)

    def test_every_setting_in_env_example_is_documented(self):
        names = set(re.findall(r"(?m)^#?\s*([A-Z][A-Z0-9_]{2,})=", read(ENV_EXAMPLE)))
        documented = read(README) + "".join(read(p) for p in glob.glob(os.path.join(DOCS_DIR, "*.md")))
        # Internal: set by the image or entrypoint.sh, never by the user.
        for name in sorted(names - {"GARMINTOKENS", "GARMIN_MCP_STATELESS_HTTP", "PORT"}):
            with self.subTest(name=name):
                self.assertIn("`%s`" % name, documented)

    def test_security_names_the_advisory_while_the_pin_has_it(self):
        match = re.search(r"(?m)^garminconnect==(\d+)\.(\d+)\.(\d+)\s*$", read(CONSTRAINTS))
        affected = bool(match) and tuple(int(x) for x in match.groups()) < (0, 3, 5)
        self.assertEqual("PYSEC-2026-3467" in read(SECURITY_MD), affected)

    def test_template_section_names_the_template_variables(self):
        # From 1.0.1 on, once docs/deploy-railway.md has the template section (DEPLOY N6, docs half).
        text = section(read(doc("deploy-railway")), "## Deploy with the Railway template")
        if text is None:
            return
        # 1.2.3: the template generates OWNER_SECRET and asks only for REPORT_TZ; a key is pasted on the setup
        # page, so the section never tells anyone to set GARMIN_PERSONAL_API_KEY, SETUP_PAGE or a sign-in bypass.
        names = set(re.findall(r"`([A-Z][A-Z0-9_]+)`", text))
        self.assertLessEqual({"OWNER_SECRET", "GARMIN_AUTH", "REPORT_TZ"}, names)
        self.assertFalse(
            names
            & {"GARMIN_PERSONAL_API_KEY", "SETUP_PAGE", "MCP_BEARER_TOKEN", "EDGE_CLIENT_IP_HEADER", "PLAN_WRITES"},
            names,
        )

    def test_no_railway_template_named_before_the_docs_have_it(self):
        # Until docs/deploy-railway.md has the template section, deploy.sh is the only Railway path:
        # no setup text or startup error may send a user to a template.
        if section(read(doc("deploy-railway")), "## Deploy with the Railway template") is not None:
            return
        for path in (
            ENV_EXAMPLE,
            DEPLOY,
            os.path.join(EXT, "auth_config.py"),
            os.path.join(ROOT, "entrypoint.sh"),
            README,
            doc("deploy-railway"),
            doc("deploy-docker"),
            doc("troubleshooting"),
        ):
            with self.subTest(file=rel(path)):
                self.assertNotRegex(read(path), r"(?i)\btemplate\b")

    def test_ext_readme_has_a_row_for_every_module(self):
        text = read(EXT_README)
        self.assertNotIn("stays the mcp version", flat(text))
        for name in ext_modules():
            with self.subTest(module=name):
                package, _, sub = name.rpartition("/")
                if not package:
                    self.assertRegex(text, r"(?m)^\| `%s` \|" % re.escape(name))
                    continue
                # A package has one row, `name/`, that names each of its files.
                row = re.search(r"(?m)^\| `%s/` \|.*$" % re.escape(package), text)
                self.assertIsNotNone(row, package + "/ has no row")
                self.assertIn("`%s`" % sub, row.group(0))


PATH_RE = re.compile(r"(?<![\w./-])((?:scripts|ext|config|recipes|docs)/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*)")


class DocPaths(unittest.TestCase):
    """T-PATH and T-CODEREF: the repository paths the docs and the code name exist."""

    def test_paths_named_in_the_docs_exist(self):
        for path in doc_files():
            text = read(path)
            if path == CHANGELOG:
                # A released section names the paths of its release (the tests were in ext/ until 1.2.4).
                released = re.search(r"(?m)^## \[\d", text)
                text = text[: released.start()] if released else text
            for match in PATH_RE.finditer(text):
                name = match.group(1).rstrip(".")
                if text[match.end() : match.end() + 1] in ("*", "<") or name.endswith(".local.md"):
                    continue  # a glob or a placeholder
                if re.search(r"(?<![\w.])v\d+\.\d+\.\d+:$", text[max(0, match.start() - 24) : match.start()]):
                    continue  # `vX.Y.Z:path` (git show): the file of an old release, not of this tree
                with self.subTest(file=rel(path), path=name):
                    self.assertTrue(os.path.exists(os.path.join(ROOT, name)))

    def test_code_cites_docs_pages_not_readme_steps(self):
        files = [
            os.path.join(ROOT, name)
            for name in (
                "Caddyfile",
                "Dockerfile",
                "entrypoint.sh",
                ".env.example",
                "compose.yaml",
                "railway.json",
                "railway.toml",
            )
        ]
        files += glob.glob(os.path.join(ROOT, "scripts", "*.sh")) + glob.glob(os.path.join(ROOT, "scripts", "*.py"))
        files += glob.glob(os.path.join(ROOT, "scripts", "cichecks", "*.py"))  # scripts/ci-checks.py's parts
        files += [os.path.join(EXT, name) for name in ext_modules()]
        files += glob.glob(os.path.join(ROOT, "config", "*"))
        for path in sorted(p for p in files if os.path.isfile(p)):
            text = read(path)
            with self.subTest(file=rel(path)):
                self.assertNotRegex(text, r'README step \d|\(README, Security\)|README "Daily status rules')
                for name in re.findall(r"docs/[\w-]+\.md", text):
                    self.assertTrue(os.path.isfile(os.path.join(ROOT, name)), name)


CHANGELOG_TYPES = ("Added", "Changed", "Deprecated", "Removed", "Fixed", "Security")


def code_version():
    """VERSION of ext/version.py, read with ast (never imported), as a tuple of three ints."""
    found = [
        node.value
        for node in ast.parse(read(VERSION_PY)).body
        if isinstance(node, ast.Assign) and [getattr(t, "id", None) for t in node.targets] == ["VERSION"]
    ]
    if len(found) != 1 or not isinstance(found[0], ast.Constant) or not isinstance(found[0].value, str):
        raise AssertionError('ext/version.py: want exactly one VERSION = "X.Y.Z"')
    if not re.match(r"^\d+\.\d+\.\d+$", found[0].value):
        raise AssertionError("ext/version.py: VERSION is not X.Y.Z")
    return tuple(int(x) for x in found[0].value.split("."))


def changelog_problems(text):
    """Keep a Changelog 1.1.0 as this project writes it."""
    import datetime

    problems = []
    intro = text.split("\n## ", 1)[0]
    for link in ("https://keepachangelog.com/en/1.1.0/", "https://semver.org/spec/v2.0.0.html"):
        if link not in intro:
            problems.append("the intro does not link " + link)
    h2 = re.findall(r"(?m)^## (.*)$", text)
    if not h2 or h2[0] != "[Unreleased]":
        problems.append("the first '## ' line is not '## [Unreleased]'")
    previous = None
    for heading in h2[1:]:
        match = re.match(r"^\[(\d+)\.(\d+)\.(\d+)\] - (\d{4}-\d{2}-\d{2})$", heading)
        if match is None:
            problems.append("not a release heading: ## " + heading)
            continue
        try:
            day = datetime.date.fromisoformat(match.group(4))
        except ValueError:
            problems.append("not a real date: ## " + heading)
            continue
        version = tuple(int(x) for x in match.groups()[:3])
        if previous and not (version < previous[0] and day <= previous[1]):
            problems.append("versions must descend and dates must not rise: ## " + heading)
        previous = (version, day)
    for heading in re.findall(r"(?m)^### (.*)$", text):
        if heading not in CHANGELOG_TYPES:
            problems.append("not a Keep a Changelog type: ### " + heading)
    # One heading of each type in [Unreleased]: a branch merged into the release candidate adds its bullet
    # under the heading already there (a second `### Fixed` would split the release notes).
    types = re.findall(r"(?m)^### (.*)$", section(text, "## [Unreleased]") or "")
    for heading in sorted({h for h in types if types.count(h) > 1}):
        problems.append(f"two '### {heading}' headings in ## [Unreleased]")
    if re.search(r"(?m)^ {0,3}\[[^\]\n]+\]:\s", text):
        problems.append("link reference definitions (none allowed)")
    return problems


def version_problems(text, version):
    """T-VER: the code version is at least the newest dated release, and while it is ahead (or nothing is
    dated yet) [Unreleased] says what is new."""
    dated = re.findall(r"(?m)^## \[(\d+)\.(\d+)\.(\d+)\] - \d{4}-\d{2}-\d{2}$", text)
    newest = tuple(int(x) for x in dated[0]) if dated else None
    unreleased = section(text, "## [Unreleased]") or ""
    if newest and version < newest:
        return ["ext/version.py is older than the newest CHANGELOG release"]
    if (newest is None or version > newest) and not re.search(r"(?m)^- ", unreleased):
        return ["ext/version.py is ahead of the CHANGELOG, and [Unreleased] lists nothing"]
    return []


class ChangelogFile(unittest.TestCase):
    def test_format(self):
        problems = changelog_problems(read(CHANGELOG))
        self.assertEqual(problems, [], "\n".join(problems))

    def test_code_version_agrees(self):
        problems = version_problems(read(CHANGELOG), code_version())
        self.assertEqual(problems, [], "\n".join(problems))

    def test_the_release_step_keeps_both_checks_green(self):
        # The release step inserts the dated heading under [Unreleased]. Once this version is already
        # released, take its heading out first so the step is replayed, not doubled.
        version = ".".join(map(str, code_version()))
        text = re.sub(r"\n## \[%s\] - \d{4}-\d{2}-\d{2}\n" % re.escape(version), "\n", read(CHANGELOG), count=1)
        # Dated no earlier than the newest release below it (dates must not rise going down).
        day = max(re.findall(r"^## \[[^\]]+\] - (\d{4}-\d{2}-\d{2})$", text, re.M), default="2026-11-18")
        text = text.replace("## [Unreleased]\n", "## [Unreleased]\n\n## [%s] - %s\n" % (version, day), 1)
        self.assertEqual(changelog_problems(text) + version_problems(text, code_version()), [])

    def test_the_checks_catch_bad_headings(self):
        good = read(CHANGELOG)
        for bad in (
            good.replace("## [Unreleased]", "## Unreleased", 1),
            good.replace("### Added", "### New", 1),
            good + "\n## [1.0.0] - 2026-02-30\n",
            good + "\n## [0.9.0] - 2026-11-01\n\n## [0.9.1] - 2026-10-01\n",
            good + "\n[1.0.0]: https://example.com\n",
            good.replace("## [Unreleased]\n", "## [Unreleased]\n\n### Fixed\n\n- a\n\n### Fixed\n\n- b\n", 1),
        ):
            with self.subTest(bad=bad[-60:]):
                self.assertTrue(changelog_problems(bad))
        self.assertTrue(
            version_problems(
                good.replace("## [Unreleased]\n", "## [Unreleased]\n\n## [9.0.0] - 2026-12-31\n", 1), (1, 0, 0)
            )
        )
        self.assertTrue(version_problems("## [Unreleased]\n\n## [0.9.0] - 2026-11-01\n", (1, 0, 0)))


class ReleaseTagInDocs(unittest.TestCase):
    """The deploy guides check out the release (`git checkout vX.Y.Z`) and the bug form's example and placeholder
    name it: the release step moves them with ext/version.py, as it moves the compose files' image versions
    (docs/maintenance.md, "Release"), and no other check reads them."""

    def test_guides_and_bug_form_name_this_version(self):
        version = ".".join(map(str, code_version()))
        for rel in ("docs/deploy-docker.md", "docs/deploy-railway.md"):  # noqa: F402 - rel() is not needed here
            with self.subTest(doc=rel):
                text = read(os.path.join(ROOT, rel))
                self.assertEqual(set(re.findall(r"git checkout (v\d+\.\d+\.\d+)\b", text)), {"v" + version})
                self.assertEqual(set(re.findall(r"in place of `(v\d+\.\d+\.\d+)`", text)), {"v" + version})
        bug = read(os.path.join(ROOT, ".github", "ISSUE_TEMPLATE", "bug.yml"))
        self.assertIn(f"placeholder: {version}\n", bug)
        self.assertEqual(set(re.findall(r"coach-mcp-for-garmin:(\d+\.\d+\.\d+)", bug)), {version})


if __name__ == "__main__":
    unittest.main()
