"""Edge files' checks: the docs' pages, links and index."""

from __future__ import annotations

import glob
import os
import re
import sys
import tempfile
import unittest
import urllib.parse

# The support module sits beside this file: found also when the file is run by path (ci-local.sh --changed).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_edge_files_support import (
    DEPLOY,
    DOCS_DIR,
    EXT,
    EXT_README,
    README,
    ROOT,
    doc,
    doc_files,
    flat,
    paragraphs,
    read,
    rel,
    section,
)

# The pages of docs/ (with evals, the optional features and the index, docs/README.md); README links each.
DOC_PAGES = (
    "README",
    "deploy-railway",
    "deploy-docker",
    "garmin-login",
    "connect-claude",
    "local-install",
    "tools",
    "daily-status",
    "weekly-status",
    "analyze-activity",
    "maintenance",
    "updates",
    "protocol",
    "how-it-works",
    "troubleshooting",
    "evals",
    "tracing",
    "history-search",
    "history-worker",
    "training-plan",
    "skills",
    "local-database",
)
# The platform guides of 1.2.3. The README links a platform's guide only once scripts/test-edge-ip.sh has passed on
# that platform (the plan's live check L17): until then each carries a "Not yet tested" note, and the docs reach
# them from other pages of docs/ only (the index, deploy-railway.md, deploy-docker.md).
PENDING_PAGES = ("deploy-render", "deploy-fly", "deploy-vps")
# Owner check-lists: linked from the docs index (docs/README.md), not from the README.
OWNER_PAGES = ("claude-surface-check",)
# Dated results pages for engineers (1.2.4): the docs index and docs/evals.md link each; the README need not.
REPORT_PAGES = ("evals-report", "evals-case-study")
# Offline lab tools (1.3.1): linked from the docs index, not from the README; the lab never ships in the image.
LAB_PAGES = ("backtest",)
# Old "What's new" sections (1.4.7), moved out of updates.md: linked from it and from the docs index.
HISTORY_PAGES = ("updates-1.2",)


# The link and anchor checker: GitHub's rules, standard library only.
FENCE = re.compile(r"(?ms)^[ \t]*(`{3,}|~{3,})[^\n]*\n.*?^[ \t]*\1[ \t]*$")
INLINE_CODE = re.compile(r"(`+)(?:(?!\1).)+?\1", re.S)
HTML_COMMENT = re.compile(r"(?s)<!--.*?-->")
# [text](target) and ![alt](target); the target may be <...>; an optional "title" follows.
LINK = re.compile(r"!?\[(?:[^\[\]\n]|\[[^\[\]\n]*\])*\]\(\s*(<[^>\n]*>|[^\s()]+)(?:\s+\"[^\"\n]*\")?\s*\)")
REF_DEF = re.compile(r"(?m)^ {0,3}\[[^\]\n]+\]:\s*(<[^>\n]*>|\S+)")
HEADING = re.compile(r"(?m)^ {0,3}(#{1,6})[ \t]+(.*?)[ \t]*#*[ \t]*$")
SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
# The README's CI status badge and its link: GitHub serves them only by absolute URL.
CI_BADGE = re.compile(
    r"^https://github\.com/[^/]+/coach-mcp-for-garmin/actions/workflows/[a-z0-9_-]+\.yml(/badge\.svg)?$"
)
# The OpenSSF Scorecard badge and its viewer page (scorecard.yml publishes the results they show).
SCORECARD_BADGE = re.compile(
    r"^https://(api\.scorecard\.dev/projects/github\.com/[^/]+/coach-mcp-for-garmin/badge"
    r"|scorecard\.dev/viewer/\?uri=github\.com/[^/]+/coach-mcp-for-garmin)$"
)
# The Glama MCP directory's listing page and its score badge (the awesome-mcp-servers list asks for this backlink).
GLAMA_LISTING = re.compile(r"^https://glama\.ai/mcp/servers/[^/]+/coach-mcp-for-garmin(/badges/score\.svg)?$")
# The Claude Desktop bundle: the newest release's (docs/local-install.md) or one release's, as server.json names
# it (the README; `ci-checks.py version` checks its tag). A release file has no relative link.
RELEASE_FILE = re.compile(
    r"^https://github\.com/[^/]+/coach-mcp-for-garmin/releases/(latest/download|download/v\d+\.\d+\.\d+)"
    r"/coach-mcp-for-garmin\.mcpb$"
)


def strip_code(text):
    """The text without fenced blocks, inline code spans and HTML comments (links there are not links)."""
    text = FENCE.sub("", text)
    text = HTML_COMMENT.sub("", text)
    return INLINE_CODE.sub("", text)


def slug(heading):
    """GitHub's anchor for a heading: lower case; letters, digits, '_', '-' and spaces kept; spaces to '-'."""
    text = re.sub(r"[^\w\- ]", "", heading.strip().lower())
    return text.replace(" ", "-")


def headings(text):
    return [m.group(2) for m in HEADING.finditer(FENCE.sub("", text))]


def anchors(text):
    seen, out = {}, set()
    for heading in headings(text):
        base = slug(heading)
        n = seen.get(base, 0)
        out.add(base if n == 0 else "%s-%d" % (base, n))
        seen[base] = n + 1
    return out


def link_targets(text):
    body = strip_code(text)
    found = [m.group(1) for m in LINK.finditer(body)] + [m.group(1) for m in REF_DEF.finditer(body)]
    return [t[1:-1] if t.startswith("<") and t.endswith(">") else t for t in found]


def link_problems(paths, root=ROOT):
    root = os.path.realpath(root)
    problems = []
    for path in paths:
        text = read(path)
        name = rel(path)
        for target in link_targets(text):
            if SCHEME.match(target):
                if not target.lower().startswith(("https://", "mailto:")):
                    problems.append("%s: link is not https: %s" % (name, target))
                elif (
                    "coach-mcp-for-garmin" in target.lower()
                    and not CI_BADGE.search(target)
                    and not SCORECARD_BADGE.search(target)
                    and not GLAMA_LISTING.search(target)
                    and not RELEASE_FILE.search(target)
                ):
                    problems.append("%s: absolute link to this repository (use a relative link): %s" % (name, target))
                continue
            part, _, anchor = target.partition("#")
            part = urllib.parse.unquote(part)
            if part.startswith("/"):
                problems.append("%s: root-absolute link: %s" % (name, target))
                continue
            dest = os.path.realpath(os.path.join(os.path.dirname(path), part)) if part else os.path.realpath(path)
            if dest != root and not dest.startswith(root + os.sep):
                problems.append("%s: link leaves the repository: %s" % (name, target))
            elif not os.path.exists(dest):
                problems.append("%s: broken link: %s" % (name, target))
            elif anchor:
                if not (dest.endswith(".md") and os.path.isfile(dest)):
                    problems.append("%s: anchor on a target that is not a Markdown file: %s" % (name, target))
                elif anchor not in anchors(read(dest)):
                    problems.append("%s: no heading for anchor: %s" % (name, target))
    return problems


class Docs(unittest.TestCase):
    """Texts pinned in the docs, read from the pages they live on."""

    def test_maintenance_says_a_new_owner_secret_leaves_the_static_bearer_alone(self):
        rotation = [
            p
            for p in paragraphs(read(doc("maintenance")))
            if "--rotate-secret" in p and "`MCP_BEARER_TOKEN` is not affected" in flat(p)
        ]
        self.assertTrue(rotation, "no paragraph on --rotate-secret says MCP_BEARER_TOKEN is not affected")

    def test_usage_text_never_puts_a_secret_on_a_command_line(self):
        # V2-4, V2-5: a real value typed in place of "..." in NAME=... would land
        # in the shell history (and with railway, in the process list).
        for name in ("test-signin.py", "test-protocol.py"):
            text = read(os.path.join(ROOT, "scripts", name)).split('"""', 2)[1]
            with self.subTest(script=name):
                self.assertNotRegex(text, r"\b(OWNER_SECRET|MCP_BEARER_TOKEN)=\S")
                self.assertIn("read -rs MCP_BEARER_TOKEN && export MCP_BEARER_TOKEN", text)
        self.assertIn(
            "asks for OWNER_SECRET at a prompt that does not echo",
            flat(read(os.path.join(ROOT, "scripts", "test-signin.py"))),
        )
        text = read(doc("deploy-railway"))
        settings = [p for p in paragraphs(text) if p.startswith("Sign-in settings")]
        self.assertEqual(len(settings), 1, "docs/deploy-railway.md: want exactly one 'Sign-in settings' paragraph")
        for needed in (
            "`OWNER_SECRET` and `MCP_BEARER_TOKEN`",
            "--rotate-secret",
            "--rotate-token",
            "never as `NAME=value`",
        ):
            with self.subTest(needed=needed):
                self.assertIn(needed, flat(settings[0]))
        self.assertIn("""read -rs VALUE && printf '%s' "$VALUE" | railway variable set NAME --stdin""", text)

    def test_protocol_check_builds_only_the_python_it_needs(self):
        # UX-V5: ci-local.sh --setup also fetches linters pinned only for Linux x86_64 and
        # macOS arm64, so it exits 1 elsewhere; the protocol check needs only the full venv.
        text = read(doc("protocol"))
        self.assertIn("python3.14 -m venv ~/.cache/coach-mcp-ci/venv-full", text)
        self.assertIn("~/.cache/coach-mcp-ci/venv-full/bin/python -B scripts/ci-checks.py install-full", text)
        commands = "\n".join(re.findall(r"(?s)```bash\n(.*?)```", text))
        self.assertNotIn("ci-local.sh", commands)
        self.assertNotRegex(flat(text), r"`scripts/ci-local\.sh --setup` makes")

    def test_docker_relogin_restarts_the_server(self):
        # UX-V1: entrypoint.sh restarts garmin-mcp after a login only when
        # /data/tokens was empty at start, so a re-login needs a restart.
        self.assertIn('if [ "$had_tokens" = no ]; then', read(os.path.join(ROOT, "entrypoint.sh")))
        for name in DOC_PAGES:
            with self.subTest(page=name):
                self.assertNotIn("picks up the new tokens by itself", flat(read(doc(name))))
        docker = [p for p in paragraphs(read(doc("maintenance"))) if p.startswith("With Docker")]
        self.assertEqual(len(docker), 1, "docs/maintenance.md: want exactly one 'With Docker' paragraph")
        self.assertIn("garmin-mcp-auth --token-path /data/tokens --force-reauth", flat(docker[0]))
        self.assertIn("docker compose restart app", flat(docker[0]))

    def test_key_to_full_switch_handles_old_tokens(self):
        switch = section(read(doc("garmin-login")), "## Switch modes")
        self.assertIsNotNone(switch, "docs/garmin-login.md: no '## Switch modes' section")
        for needed in ("docker compose restart app", 'kill "$(cat /tmp/garmin-mcp.pid)"', "--force-reauth"):
            with self.subTest(needed=needed):
                self.assertIn(needed, flat(switch))

    def test_deploy_stop_wording_matches_the_script_order(self):
        # A first deploy checks GARMIN_AUTH and REPORT_TZ before railway init/add creates anything.
        text = flat(read(doc("deploy-railway")))
        self.assertNotIn("may already have created the empty project and service", text)
        self.assertIn("checks `GARMIN_AUTH` and `REPORT_TZ` before it creates anything", text)
        code = read(DEPLOY)
        first_deploy = code.index("if [[ $FRESH == true ]]; then")
        self.assertLess(first_deploy, code.index('railway init "${INIT_ARGS[@]}"'))
        self.assertLess(first_deploy, code.index('railway add --service "$SERVICE"'))

    def test_ext_readme_lists_the_sign_in_modules(self):
        text = read(EXT_README)
        for needed in ("auth_config.py", "auth_store.py", "owner_auth/", "auth_http.py", "set_asgi_middleware"):
            with self.subTest(needed=needed):
                self.assertTrue(needed in text, "ext/README.md does not mention " + needed)

    def test_ext_readme_documents_tool_errors_and_the_text_filter(self):
        text = read(EXT_README)
        joined = flat(text)
        at = joined.lower().find("error executing tool")
        self.assertEqual(at, -1, "ext/README.md presents the SDK's error text: " + joined[max(at - 80, 0) : at + 80])
        self.assertTrue(
            re.search(r"(?m)^## Tool errors and text from Garmin$", text),
            "ext/README.md has no section 'Tool errors and text from Garmin'",
        )
        for module in ("text_hygiene.py", "tool_errors/", "server_instructions.py"):
            with self.subTest(module=module):
                self.assertTrue(
                    re.search(r"(?m)^\| `%s` \|" % re.escape(module), text),
                    "ext/README.md: the file table has no row for " + module,
                )


class DocLinks(unittest.TestCase):
    """T-LINK and T-HEAD: every relative link and anchor resolves; headings stay plain."""

    def test_every_link_and_anchor_resolves(self):
        problems = link_problems(doc_files())
        self.assertEqual(problems, [], "\n".join(problems))

    def test_headings_hold_no_link_or_emphasis(self):
        for path in doc_files():
            for heading in headings(read(path)):
                with self.subTest(file=rel(path), heading=heading):
                    self.assertNotIn("](", heading)
                    self.assertNotRegex(heading, r"(^|\W)_|_(\W|$)|\*")

    def test_the_checker_finds_what_it_must(self):
        # The checker itself, on a throwaway tree: each broken form is reported, the good ones are not.
        with tempfile.TemporaryDirectory(prefix="doclinks-") as tmp:
            os.makedirs(os.path.join(tmp, "docs"))
            with open(os.path.join(tmp, "docs", "b.md"), "w", encoding="utf-8") as f:
                f.write("# B\n\n## Get `get_daily_status` fields\n\n## Dup\n\n## Dup\n")
            page = os.path.join(tmp, "a.md")
            with open(page, "w", encoding="utf-8") as f:
                f.write(
                    "[ok](docs/b.md#get-get_daily_status-fields) [ok](docs/b.md#dup-1) [ok](#a)\n"
                    "`[code](missing.md)`\n\n```\n[fence](missing.md)\n```\n<!-- [c](missing.md) -->\n\n"
                    "# A\n\n[x](missing.md) [x](docs/b.md#nope) [x](docs/b.md#dup-2) [x](/abs.md)\n"
                    "[x](http://example.com) [x](https://github.com/someone/coach-mcp-for-garmin)\n"
                    "[ok](https://scorecard.dev/viewer/?uri=github.com/someone/coach-mcp-for-garmin)\n"
                    "![ok](https://api.scorecard.dev/projects/github.com/someone/coach-mcp-for-garmin/badge)\n"
                    "[![ok](https://glama.ai/mcp/servers/someone/coach-mcp-for-garmin/badges/score.svg)](https://glama.ai/mcp/servers/someone/coach-mcp-for-garmin)\n"
                    "[x](../../outside.md)\n"
                )
            problems = link_problems([page], root=tmp)
        self.assertEqual(len(problems), 7, "\n".join(problems))
        for word in (
            "broken link: missing.md",
            "no heading for anchor: docs/b.md#nope",
            "no heading for anchor: docs/b.md#dup-2",
            "root-absolute",
            "not https",
            "absolute link to this repository",
            "leaves the repository",
        ):
            with self.subTest(word=word):
                self.assertTrue(any(word in p for p in problems), word)


class DocIndex(unittest.TestCase):
    """T-INDEX and T-QS: the doc pages, the README links, a one-screen quickstart."""

    def test_docs_holds_exactly_the_doc_pages_and_readme_links_them(self):
        present = sorted(os.path.basename(p)[:-3] for p in glob.glob(os.path.join(DOCS_DIR, "*.md")))
        self.assertEqual(
            present, sorted(DOC_PAGES + PENDING_PAGES + OWNER_PAGES + REPORT_PAGES + LAB_PAGES + HISTORY_PAGES)
        )
        index = {t.partition("#")[0] for t in link_targets(read(doc("README")))}
        for page in OWNER_PAGES + LAB_PAGES + HISTORY_PAGES:
            with self.subTest(index_page=page):
                self.assertIn("%s.md" % page, index)
        for page in REPORT_PAGES:
            for other in ("README", "evals"):
                with self.subTest(report=page, linked_from=other):
                    self.assertIn("%s.md" % page, {t.partition("#")[0] for t in link_targets(read(doc(other)))})
        readme = read(README)
        for page in PENDING_PAGES:
            with self.subTest(pending=page):
                text = read(doc(page))
                if "docs/%s.md" % page not in readme:
                    # Not linked yet: the page says why, and another page reaches it.
                    self.assertIn("Not yet tested", text)
                    self.assertTrue(any("%s.md" % page in read(doc(other)) for other in DOC_PAGES), page)
        targets = {t.partition("#")[0] for t in link_targets(read(README))}
        for needed in ["docs/%s.md" % page for page in DOC_PAGES] + [
            "ext/README.md",
            "SECURITY.md",
            "CHANGELOG.md",
            "LICENSE",
        ]:
            with self.subTest(link=needed):
                self.assertIn(needed, targets)

    def test_readme_and_docs_index_carry_the_product_name(self):
        # 1.2.4: the README title said coach-mcp-for-garmin after 1.2.3 renamed the product. The name is
        # read from setup_page.py's text, not imported, so this test needs no server modules.
        match = re.search(r'(?m)^PRODUCT_NAME = "([^"]+)"$', read(os.path.join(EXT, "setup_page.py")))
        self.assertIsNotNone(match, "setup_page.py has no PRODUCT_NAME")
        name = match.group(1)
        h1 = re.search(r"(?m)^# (.+)$", read(README))
        self.assertIsNotNone(h1, "README has no H1")
        self.assertEqual(h1.group(1).strip(), name)
        self.assertIn(name, read(os.path.join(DOCS_DIR, "README.md")))

    def test_quickstart_fits_one_screen(self):
        text = read(README)
        match = re.search(r"(?ms)^## Quickstart$.*?(?=^## |\Z)", text)
        self.assertIsNotNone(match, "README has no '## Quickstart'")
        lines = match.group(0).rstrip("\n").splitlines()
        self.assertLessEqual(len(lines), 40, "the quickstart has %d lines" % len(lines))
        for needed in ("`full`", "`key`", "`GARMIN_AUTH`", "Railway", "Docker", "Cloudflare Tunnel", "owner secret"):
            with self.subTest(needed=needed):
                self.assertIn(needed, flat(match.group(0)))


if __name__ == "__main__":
    unittest.main()
