#!/usr/bin/env python3
"""Release gate for maintainers: checks this repository before the tag v<version>.

    python3 scripts/release-check.py --version 1.0.0 [--denylist FILE] [--expect-tag] [--since COMMIT]
                                     [--repo PATH]

Read-only: it never tags, commits or pushes, and every git call uses
`git --no-optional-locks`. The HEAD tree is read from `git archive HEAD` into a
temporary folder that is removed afterwards. Checks R1-R14: the version in
ext/version.py (read with ast, never imported), the CHANGELOG heading with the
UTC date of HEAD's commit, a clean tree on main, the tag state, GitHub noreply
emails in every commit, +0000 offsets in the commits since the previous release
tag (before the first tag: since BASELINE, or --since COMMIT) and on the
tag itself, tracked-file hygiene (no secrets, caches, settings.local.json or
gitlinks), gitleaks on the HEAD tree and the history, a private denylist (kept
outside the repository; its entries are never printed; for an entry marked
`history-ok:`, a value old public history already holds, the history is searched
only after the previous release tag), script modes, and the version of the
published images that compose.yaml and compose.history.yaml name
(the release's own: the tag publishes exactly those images), and the deploy
templates (render.yaml, fly.toml, deploy/coolify/compose.yaml and the spec
deploy/railway/TEMPLATES.md): the same image version, and none of the settings
a template must not set (check_templates; a compose file or template missing
from the HEAD tree fails its check), and no commit id in a tracked file that is
not in HEAD's history (check_commit_ids: a release branch's ids do not survive
the squash), and server.json's .mcpb entry (check_bundle: the release's URL and
the SHA-256 of the bundle scripts/build-mcpb.py of the HEAD tree builds from
it, the bytes the release workflow will build).
Exit 0 only on RESULT: PASS. Standard library plus the git and gitleaks
executables; any python3 3.10 or newer runs it.
"""

import argparse
import ast
import fnmatch
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

# release_identity.py sits beside this script: found also when the script is loaded by path (the tests do).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from release_identity import is_noreply, is_utc

VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
REQUIRED_FILES = (".gitignore", "LICENSE", "README.md", "CHANGELOG.md", "SECURITY.md")
FORBIDDEN_NAMES = (
    "*.sqlite*",
    "*.token",
    "*.secret",
    "garmin_tokens.json",
    "*garmin_tokens.base64*",
    "*garminconnect_base64*",
    "*.pyc",
    ".DS_Store",
    "settings.local.json",
)
FORBIDDEN_DIRS = ("tokens", "garmin-key", "__pycache__")
# The commits up to this one were made before the +0000 rule and keep their
# local offsets (rewriting published history is not worth it). Before the first
# release tag, R6 checks offsets only in the commits after it; once a tag
# exists, only the commits after the newest tag. A repository without this
# commit (a fork with new history, the tests) is checked in full.
BASELINE = "7b9c03e68a509715a04cc4ddc49b3d0c9179ff74"
# Commits R6 lets carry an email that is not a GitHub noreply address (and a local time zone offset).
# Both are squash commits on main that GitHub made itself and stamped with the account's personal address
# and local time: "Release 1.2.0" (the web merge button) and "Release 1.2.3" (`gh pr merge --squash`, which
# merges through the API: a local noreply identity does not help while the account's "Keep my email
# addresses private" is off). main's rules refuse a force-push, and the owner decided on 2026-12-03 to keep
# the history and exempt exactly these commits. Releases are now built locally (git commit-tree, TZ=UTC,
# the noreply identity) and pushed to main as a fast-forward, so never add another id. Full commit ids
# only, never a pattern or an address: any other commit with that address still fails
# (docs/maintenance.md, "History and the merge rule").
KNOWN_WEB_MERGES = frozenset(
    {
        "61e69215e49dc451c275cfd652b9dfca521cc0b8",  # Release 1.2.0
        "c952cad9f25ff199a44b95340d6b5b885cf4caa3",  # Release 1.2.3
    }
)

# A denylist line `history-ok:VALUE` marks a value that old public history already holds and that the owner
# accepted there (docs/maintenance.md, "The private denylist"): R9 still looks for it in the HEAD tree, file
# names and commit and tag metadata, but in the history only after the previous release tag (scope_base), so
# the old commits pass and a new copy in any later commit, on any branch, fails.
HISTORY_OK = "history-ok:"
# A line that starts like HISTORY_OK in another case or spelling (`History-OK:`, `history ok:`, `historyok:`).
_NEAR_HISTORY_OK = re.compile(r"history[\s_-]*ok\s*:", re.I)


class GitError(Exception):
    pass


class Repo:
    def __init__(self, path):
        self.path = path

    def git(self, *args, env_extra=None, check=True, binary=False):
        env = dict(os.environ)
        env["GIT_TERMINAL_PROMPT"] = "0"
        if env_extra:
            env.update(env_extra)
        try:
            proc = subprocess.run(
                ["git", "--no-optional-locks", "-C", self.path] + list(args),
                capture_output=True,
                env=env,
                timeout=300,
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            raise GitError(type(e).__name__) from None
        if check and proc.returncode != 0:
            raise GitError(f"git {args[0]} exit {proc.returncode}")
        if binary:
            return proc.returncode, proc.stdout
        return proc.returncode, proc.stdout.decode("utf-8", "replace")

    def out(self, *args, **kw):
        return self.git(*args, **kw)[1]


def forbidden(path):
    base = path.rsplit("/", 1)[-1]
    if base != ".env.example" and (base == ".env" or base.startswith(".env.") or base.endswith(".env")):
        return True
    if any(fnmatch.fnmatchcase(base, p) for p in FORBIDDEN_NAMES):
        return True
    return any(seg in FORBIDDEN_DIRS for seg in path.split("/")[:-1])


def check_version_file(path, version):
    """(ok, detail)."""
    try:
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read(), filename="ext/version.py")
    except (OSError, SyntaxError, ValueError) as e:
        return False, f"ext/version.py is not readable ({type(e).__name__})"
    values = []
    for node in tree.body:
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            targets = [node.target]
        if any(isinstance(t, ast.Name) and t.id == "VERSION" for t in targets):
            values.append(node.value)
    if len(values) != 1:
        return False, f"ext/version.py has {len(values)} top-level VERSION assignments (expected 1)"
    v = values[0]
    if not (isinstance(v, ast.Constant) and isinstance(v.value, str)):
        return False, "ext/version.py VERSION is not a string"
    if not VERSION_RE.match(v.value):
        return False, "ext/version.py VERSION is not in the form N.N.N"
    if v.value != version:
        return False, f"ext/version.py VERSION is {v.value}, not {version}"
    return True, f"ext/version.py VERSION is {version}"


IMAGE = "ghcr.io/ivgenich/coach-mcp-for-garmin"
IMAGE_FILES = (
    ("compose.yaml", "COACH_IMAGE", IMAGE),
    ("compose.history.yaml", "COACH_HISTORY_IMAGE", IMAGE + "-history"),
)


def check_images(tree_dir, version):
    """(ok, detail): each compose file in the HEAD tree names its published image once, as
    ${VAR:-IMAGE:<version>}. A missing one fails: moved or renamed, it would be released unchecked."""
    found, problems = [], []
    for rel, var, image in IMAGE_FILES:
        try:
            with open(os.path.join(tree_dir, rel), encoding="utf-8") as f:
                code = "\n".join(x for x in f.read().splitlines() if not x.lstrip().startswith("#"))
        except OSError:
            problems.append(f"{rel} is not in the HEAD tree")
            continue
        found.append(rel)
        refs = re.findall(r"ghcr\.io/[^\s\"'}]+", code)
        want = f"{image}:{version}"
        if refs != [want] or "${" + var + ":-" + want + "}" not in code:
            problems.append(f"{rel} names {', '.join(refs) or 'no published image'}, not ${{{var}:-{want}}}")
    if problems:
        return False, "; ".join(problems)
    return True, f"{' and '.join(found)} name the published images at {version}"


# The deploy templates (docs/deploy-railway.md, deploy-render.md, deploy-fly.md, deploy-vps.md). Each deploys one
# person's server from the published image, so none may set what skips or widens the sign-in, writes to Garmin,
# holds Garmin credentials or a key, turns the setup page off, or names a client-IP header other than the
# platform's own (the server picks it: ext/auth_config.py). The owner secret and the history token key are
# generated by the platform, never written in the file.
TEMPLATE_FILES = ("render.yaml", "fly.toml", "deploy/coolify/compose.yaml", "deploy/railway/TEMPLATES.md")
TEMPLATE_FORBIDDEN = (
    "MCP_BEARER_TOKEN",
    "ALLOWED_REDIRECT_URIS",
    "ALLOWED_ORIGINS",
    "ORIGIN_CHECK",
    "PLAN_WRITES",
    "GARMIN_PERSONAL_API_KEY",
    "SETUP_PAGE",
    "EDGE_CLIENT_IP_HEADER",
)
TEMPLATE_FORBIDDEN_PREFIXES = ("GARMIN_EMAIL", "GARMIN_PASSWORD")
TEMPLATE_GENERATED = ("OWNER_SECRET", "HISTORY_TOKEN_KEY")
# A generator per platform: Render's generateValue, Railway's secret() with its alphabet named (or a reference to
# the app service's value), Coolify's magic variables. Fly.io has none: its secret is set with `fly secrets`.
GENERATORS = {
    "render.yaml": re.compile(r"generateValue: true"),
    "deploy/railway/TEMPLATES.md": re.compile(r'`\$\{\{secret\(\d+, "[!-~]+"\)\}\}`|`\$\{\{app\.[A-Z_]+\}\}`'),
    "deploy/coolify/compose.yaml": re.compile(r"\$\{SERVICE_(?:PASSWORD_64|HEX_64|REALBASE64)_[A-Z0-9]+\}"),
}
TEMPLATE_IMAGE_RE = re.compile(r"ghcr\.io/ivgenich/coach-mcp-for-garmin(?:-history)?(?::([^\s\"'`)@]*))?")


def template_settings(rel, text):
    """[(name, value)] for the environment variables a template file sets, as text: render.yaml's envVars
    (`- key: NAME` and the lines under it), fly.toml's [env] table, the Coolify compose file's environment
    mappings (upper-case keys) and TEMPLATES.md's variable table rows (`| `NAME` | value |`). Comments are
    skipped. Standard library only: these files are small and written in one style."""
    lines = text.splitlines()
    out = []
    if rel.endswith(".md"):
        for line in lines:
            m = re.match(r"\|\s*`([A-Z][A-Z0-9_]*)`\s*\|([^|]*)\|", line)
            if m:
                out.append((m.group(1), m.group(2).strip()))
        return out
    code = [x for x in lines if not x.lstrip().startswith("#")]
    if rel == "render.yaml":
        for i, line in enumerate(code):
            m = re.match(r"(\s*)- key:\s*([A-Za-z0-9_]+)\s*$", line)
            if not m:
                continue
            body = []
            for nxt in code[i + 1 :]:
                if re.match(r"\s*- ", nxt) or len(nxt) - len(nxt.lstrip()) <= len(m.group(1)):
                    break
                body.append(nxt.strip())
            out.append((m.group(2), " ".join(body)))
        return out
    if rel == "fly.toml":
        section = ""
        for line in code:
            head = re.match(r"\s*\[+([^\]]+)\]+\s*$", line)
            if head:
                section = head.group(1).strip()
                continue
            m = re.match(r"\s*([A-Za-z0-9_]+)\s*=\s*(.*)$", line)
            if m and section == "env":
                out.append((m.group(1), m.group(2).strip().strip('"')))
        return out
    for line in code:
        m = re.match(r"\s+-?\s*([A-Z][A-Z0-9_]*)\s*[:=]\s*(.*)$", line)
        if m:
            out.append((m.group(1), m.group(2).strip().strip('"')))
    return out


def template_problems(rel, text, version):
    """The problems of one template file: its image references (each the release's own version, at least one),
    a forbidden setting, a literal owner secret or token key, a Railway secret() without its alphabet, and
    no generated owner secret where the platform can generate one."""
    problems = []
    code = "\n".join(x for x in text.splitlines() if not x.lstrip().startswith("#"))
    tags = [m.group(1) or "" for m in TEMPLATE_IMAGE_RE.finditer(code)]
    if not tags:
        problems.append(f"{rel} names no published image")
    elif any(t != version for t in tags):
        problems.append(
            f"{rel} names the image at {', '.join(sorted(set(t or '(no tag)' for t in tags)))}, not {version}"
        )
    settings = template_settings(rel, text)
    for name, value in settings:
        if name in TEMPLATE_FORBIDDEN or name.startswith(TEMPLATE_FORBIDDEN_PREFIXES):
            if not (rel == "deploy/coolify/compose.yaml" and name == "EDGE_CLIENT_IP_HEADER" and value == "X-Real-IP"):
                problems.append(f"{rel} sets {name}, which a template must not set")
        if name in TEMPLATE_GENERATED:
            generator = GENERATORS.get(rel)
            if generator is None or not generator.fullmatch(value):
                problems.append(
                    f"{rel} gives {name} a value that is not the platform's generator (the value is not shown)"
                )
    if re.search(r"\$\{\{\s*secret\(\s*\d*\s*\)\s*\}\}", code):
        problems.append(f"{rel} calls secret() without naming its alphabet")
    if rel in GENERATORS and "OWNER_SECRET" not in {name for name, _ in settings}:
        problems.append(f"{rel} does not generate OWNER_SECRET")
    return problems


def check_templates(tree_dir, version):
    """(ok, detail) for R12: every template file (TEMPLATE_FILES) is in the HEAD tree and passes
    template_problems. A missing one fails: moved or renamed, it would be released unchecked."""
    found, problems = [], []
    for rel in TEMPLATE_FILES:
        try:
            with open(os.path.join(tree_dir, rel), encoding="utf-8") as f:
                text = f.read()
        except OSError:
            problems.append(f"{rel} is not in the HEAD tree")
            continue
        found.append(rel)
        problems += template_problems(rel, text, version)
    if problems:
        return False, "; ".join(problems)
    return True, f"{len(found)} deploy templates name the images at {version} and set nothing they must not"


def check_bundle(tree_dir, version):
    """(ok, detail) for R14: server.json's mcpb package names the release's file and the SHA-256 of the bundle
    that scripts/build-mcpb.py of the HEAD tree builds from that tree (the same bytes on every build, so the
    release workflow's file will match). The script is the HEAD tree's own, standard library only."""
    script = os.path.join(tree_dir, "scripts", "build-mcpb.py")
    if not os.path.isfile(script):
        return False, "scripts/build-mcpb.py is not in the HEAD tree"
    try:
        spec = importlib.util.spec_from_file_location("build_mcpb_of_head", script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        data, built = module.bundle(tree_dir)
        with open(os.path.join(tree_dir, "server.json"), encoding="utf-8") as f:
            text = f.read()
    except (OSError, ValueError, SyntaxError, AttributeError) as e:
        return False, f"cannot build the bundle from the HEAD tree ({type(e).__name__}: {str(e)[:200]})"
    sha = hashlib.sha256(data).hexdigest()
    problems = ([f"the HEAD tree's version is {built}, not {version}"] if built != version else []) + list(
        module.server_json_problems(text, version, sha)
    )
    if problems:
        return False, "; ".join(problems)
    return True, f"server.json names the release's coach-mcp-for-garmin.mcpb, sha256 {sha}"


# A word of 7 to 40 lowercase hex digits, with a letter and a digit (an abbreviated or full commit id).
HEX_WORD_RE = re.compile(r"(?<![0-9A-Za-z_])(?=[0-9a-f]*[a-f])(?=[0-9a-f]*[0-9])[0-9a-f]{7,40}(?![0-9A-Za-z_])")
R13_SHOWN = 10


def check_commit_ids(repo, tree_dir, files):
    """(ok, detail) for R13: every word of the HEAD tree's text files that git resolves to a commit here is in
    HEAD's history. A release branch's commit ids do not survive the squash (docs/maintenance.md, "History and
    the merge rule"). A word that resolves to nothing here (an upstream commit, a hash, a UUID part) is not
    checked."""
    mentions = {}
    for rel in sorted(files):
        try:
            with open(os.path.join(tree_dir, rel), "rb") as f:
                data = f.read()
        except OSError:
            continue
        if b"\0" in data:
            continue
        for number, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
            for word in HEX_WORD_RE.findall(line):
                mentions.setdefault(word, []).append(f"{rel}:{number}")
    outside = []
    for word in sorted(mentions):
        code, sha = repo.git("rev-parse", "-q", "--verify", f"{word}^{{commit}}", check=False)
        if code != 0:
            continue
        if repo.git("merge-base", "--is-ancestor", sha.strip(), "HEAD", check=False)[0] != 0:
            outside.extend(f"{where} ({word})" for where in mentions[word])
    if not outside:
        return True, "every commit id a tracked file names is in HEAD's history"
    shown = sorted(outside)[:R13_SHOWN]
    more = f" and {len(outside) - len(shown)} more" if len(outside) > len(shown) else ""
    noun = "line names" if len(outside) == 1 else "lines name"
    return False, (
        f"{len(outside)} tracked {noun} a commit outside HEAD's history (a branch commit id does not "
        f"survive the squash; name the release or describe the change): " + ", ".join(shown) + more
    )


def check_changelog(text, version, day):
    lines = [x.rstrip() for x in text.splitlines()]
    try:
        start = lines.index("## [Unreleased]")
    except ValueError:
        return False, 'CHANGELOG.md has no line "## [Unreleased]"'
    heading = next((x for x in lines[start + 1 :] if x.startswith("## [")), None)
    want = f"## [{version}] - {day}"
    if heading is None:
        return False, f'CHANGELOG.md has no release heading after "## [Unreleased]" (expected "{want}")'
    if "[YANKED]" in heading.upper():
        return False, "the first release heading is marked [YANKED]"
    if heading != want:
        m = re.match(r"^## \[([^\]]*)\] - (\d{4}-\d\d-\d\d)$", heading)
        if m and m.group(1) == version:
            return False, (
                f"the {version} heading has the date {m.group(2)}, not {day} (the UTC date of HEAD's commit)"
            )
        return False, f'the first release heading after "## [Unreleased]" is not "{want}"'
    return True, f'"## [Unreleased]" and "{want}" (the UTC date of HEAD\'s commit)'


def read_tree(repo, dest):
    """Extract HEAD's tree into dest; returns the list of file paths."""
    _, data = repo.git("archive", "--format=tar", "HEAD", binary=True)
    names = []
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        members = [m for m in tar.getmembers() if m.isfile() or m.isdir()]
        if hasattr(tarfile, "data_filter"):
            tar.extractall(dest, members=members, filter="data")
        else:  # pragma: no cover - Python without the extraction filters
            # S202: files and folders only (above), and no name that leaves dest.
            tar.extractall(  # noqa: S202
                dest,
                members=[m for m in members if not m.name.startswith(("/", "..")) and ".." not in m.name.split("/")],
            )
        names = [m.name for m in members if m.isfile()]
    return names


def run_gitleaks(exe, args, report_dir, tree_dir=None):
    """(ok, findings as 'RuleID path' strings, error text)."""
    report = os.path.join(report_dir, f"gitleaks-{len(os.listdir(report_dir))}.json")
    cmd = (
        [exe]
        + args
        + ["--no-banner", "--redact", "--exit-code", "1", "--report-format", "json", "--report-path", report]
    )
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=600, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, [], type(e).__name__
    findings = []
    try:
        with open(report, encoding="utf-8") as f:
            data = json.load(f)
        for item in data if isinstance(data, list) else []:
            rule = str(item.get("RuleID", "?"))
            path = str(item.get("File", "?"))
            if tree_dir and path.startswith(tree_dir):
                path = path[len(tree_dir) :].lstrip("/")
            rule = rule if re.match(r"^[A-Za-z0-9_.-]{1,64}$", rule) else "?"
            path = path if re.match(r"^[A-Za-z0-9_./ -]{1,200}$", path) else "?"
            findings.append(f"{rule} in {path}")
    except (OSError, ValueError, AttributeError):
        pass
    if proc.returncode == 0:
        return True, [], ""
    return False, findings, f"exit {proc.returncode}"


def count_bad_mail(rows):
    """Count `%H NUL %ae NUL %ce` log rows with a non-noreply email, skipping KNOWN_WEB_MERGES."""
    bad = 0
    for row in rows:
        sha, _, mails = row.partition("\0")
        if sha.strip() in KNOWN_WEB_MERGES:
            continue
        if not all(is_noreply(e) for e in mails.split("\0")):
            bad += 1
    return bad


def count_bad_zone(rows):
    """(rows with an offset other than +0000, rows checked) of `%H %ad %cd` log rows (--date=format:%z), skipping
    KNOWN_WEB_MERGES: their offset is GitHub's too."""
    rows = [r.split() for r in rows if r.strip()]
    rows = [r for r in rows if r[0] not in KNOWN_WEB_MERGES]
    return sum(1 for r in rows if not all(is_utc(o) for o in r[1:])), len(rows)


def scope_base(repo, tag, since):
    """(the commit the checked commits come after, words for the output): the newest release tag in HEAD's
    history other than `tag`, else `since` or BASELINE when HEAD's history holds it. None: the whole history.
    R6 checks offsets, and R9 the history of HISTORY_OK entries, only after it."""
    if since is None:
        code, prev = repo.git(
            "describe", "--tags", "--abbrev=0", "--match", "v*", "--exclude", tag, "HEAD", check=False
        )
        if code == 0 and prev.strip():
            prev = prev.strip()
            return f"refs/tags/{prev}", f"since {prev}" if re.match(
                r"^[A-Za-z0-9_.-]{1,64}$", prev
            ) else "since the previous tag"
        since = BASELINE
    code, base = repo.git("rev-parse", "-q", "--verify", f"{since}^{{commit}}", check=False)
    if code == 0:
        base = base.strip()
        if repo.git("merge-base", "--is-ancestor", base, "HEAD", check=False)[0] == 0:
            return base, f"after commit {base[:7]}"
    return None, "of HEAD's history"


def offset_scope(repo, tag, since):
    """(revision range, words for the output) of the commits whose offsets R6 checks."""
    base, words = scope_base(repo, tag, since)
    return (f"{base}..HEAD" if base else "HEAD"), words


def read_denylist(path):
    """The denylist's entries as (value, history_ok), one a non-empty line, or a problem (str). A line
    `history-ok:VALUE` (HISTORY_OK) marks a value that old public history already holds."""
    try:
        with open(path, encoding="utf-8") as f:
            lines = [x.strip() for x in f.read().splitlines() if x.strip()]
    except OSError:
        return "the denylist is not readable"
    entries = []
    for i, line in enumerate(lines, 1):
        ok = line.startswith(HISTORY_OK)
        if not ok and _NEAR_HISTORY_OK.match(line):
            # Read as a value, the line would never match: R9 would pass without looking for what follows.
            return f"denylist entry #{i} starts like {HISTORY_OK} but not exactly: write the prefix as {HISTORY_OK}"
        value = line[len(HISTORY_OK) :].strip() if ok else line
        if not value:
            return f"denylist entry #{i} has nothing after {HISTORY_OK}"
        entries.append((value, ok))
    return entries


def without_known_identities(text):
    """Log text whose records start with \x02, the full commit id and \x00 (`%x02%H%x00` then author, committer
    and message): each record without its id, and a KNOWN_WEB_MERGES commit without its author and committer
    (the owner accepted their address, as R6 does), so R9 still reads its message and diff. Records end in
    \x01, so no entry matches across two of them."""
    out = []
    for rec in text.split("\x02"):
        sha, sep, rest = rec.partition("\x00")
        if sep and re.fullmatch(r"[0-9a-f]{40}", sha):
            rec = rest.split("\x00", 4)[-1] if sha in KNOWN_WEB_MERGES else rest
        out.append(rec)
    return "\x01".join(out)


def denylist_hits(repo, tree_dir, tree_files, entries, base):
    """R9: "entry #N found in <where>" for each denylist entry found in the HEAD tree (contents or a file name),
    commit or tag metadata, or the history (`git log -p --all`); a HISTORY_OK entry only in the history after
    `base` (scope_base: every ref, minus what `base` reaches; None: the whole history). Never the entry itself."""
    places = []
    for f in sorted(tree_files):
        try:
            with open(os.path.join(tree_dir, f), "rb") as fh:
                places.append((f, fh.read().decode("utf-8", "replace").lower(), f.lower()))
        except OSError:
            continue
    log_format = "--format=%x02%H%x00%an%x00%ae%x00%cn%x00%ce%x00%B"
    meta = without_known_identities(repo.out("log", "--all", log_format)).lower()
    tags = repo.out(
        "for-each-ref", "refs/tags", "--format=%(refname:short)%00%(taggername)%00%(taggeremail)%00%(contents)"
    ).lower()
    history = without_known_identities(repo.out("log", "-p", "--all", log_format)).lower()
    recent = history
    if base and any(ok for _, ok in entries):
        recent = without_known_identities(repo.out("log", "-p", "--all", f"^{base}", log_format)).lower()
    hits = []
    for i, (entry, ok) in enumerate(entries, 1):
        e = entry.lower()
        where = None
        for name, text, lname in places:
            if e in lname:
                where = "a file name (HEAD tree)"
                break
            if e in text:
                where = (
                    name if re.match(r"^[A-Za-z0-9_./ -]{1,200}$", name) and e not in lname else "a file"
                ) + " (HEAD tree)"
                break
        if where is None and e in meta:
            where = "commit metadata"
        if where is None and e in tags:
            where = "tag metadata"
        if where is None and e in (recent if ok else history):
            where = "history"
        if where is not None:
            hits.append(f"entry #{i}{' (history-ok)' if ok else ''} found in {where}")
    return hits


def script_modes(repo, tree_dir):
    """(scripts that must be executable, those of them that are not in the index): every scripts/*.sh, and every
    scripts/*.py that starts with #!."""
    staged = repo.out("ls-files", "-s", "--", "scripts")
    scripts, not_exec = 0, []
    for line in staged.splitlines():
        meta_part, _, path = line.partition("\t")
        if path.count("/") != 1 or not path.startswith("scripts/"):
            continue
        mode = meta_part.split(" ")[0]
        if path.endswith(".sh"):
            needs = True
        elif path.endswith(".py"):
            try:
                with open(os.path.join(tree_dir, path), "rb") as fh:
                    needs = fh.read(2) == b"#!"
            except OSError:
                _, blob = repo.git("show", f":{path}", binary=True, check=False)
                needs = blob[:2] == b"#!"
        else:
            needs = False
        if needs:
            scripts += 1
            if mode != "100755":
                not_exec.append(path)
    return scripts, not_exec


def add_results(add, checks):
    """add(PASS or FAIL, id, detail) for each (id, (ok, detail)) of `checks`, in order."""
    for rid, (ok, detail) in checks:
        add("PASS" if ok else "FAIL", rid, detail)


def main(argv=None):
    p = argparse.ArgumentParser(prog="release-check.py", description="Read-only release gate (R1-R14).")
    p.add_argument("--version", required=True, help="the release version, e.g. 1.0.0")
    p.add_argument(
        "--denylist",
        metavar="FILE",
        help="personal details to look for, one per line (kept outside "
        f"the repository; never printed); a line {HISTORY_OK}VALUE: a value old public history already "
        "holds, looked for in the history only after the previous release tag",
    )
    p.add_argument("--expect-tag", action="store_true", help="v<version> must exist, be annotated and point at HEAD")
    p.add_argument(
        "--since",
        metavar="COMMIT",
        help="check date offsets only in the commits after this one (default: "
        "the newest release tag, else the built-in baseline)",
    )
    p.add_argument(
        "--repo",
        default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        help="the repository (default: this one)",
    )
    args = p.parse_args(argv)
    version = args.version
    if not VERSION_RE.match(version):
        print("release-check: --version must look like 1.0.0")
        return 2
    repo_path = os.path.realpath(args.repo)
    if not os.path.isdir(repo_path):
        print("release-check: --repo is not a folder")
        return 2
    if args.denylist:
        deny_path = os.path.realpath(args.denylist)
        if os.path.commonpath([deny_path, repo_path]) == repo_path:
            print("release-check: keep the denylist outside the repository")
            return 2
        entries = read_denylist(deny_path)
        if isinstance(entries, str):
            print(f"release-check: {entries}")
            return 2
    repo = Repo(repo_path)
    try:
        repo.out("rev-parse", "--verify", "HEAD^{commit}")
    except GitError:
        print("release-check: not a git repository with a commit")
        return 2
    if args.since is not None:
        code = (
            1
            if args.since.startswith("-")
            else repo.git("rev-parse", "-q", "--verify", f"{args.since}^{{commit}}", check=False)[0]
        )
        if code != 0 or repo.git("merge-base", "--is-ancestor", args.since, "HEAD", check=False)[0] != 0:
            print("release-check: --since is not a commit in HEAD's history")
            return 2

    results = []  # (status, line)

    def add(status, rid, text):
        results.append(status)
        print(f"{status} {rid} {text}", flush=True)

    tag = f"v{version}"
    head = repo.out("rev-parse", "HEAD").strip()
    tmp = tempfile.mkdtemp(prefix="release-check-")
    try:
        tree_dir = os.path.join(tmp, "tree")
        report_dir = os.path.join(tmp, "reports")
        os.mkdir(tree_dir)
        os.mkdir(report_dir)
        try:
            tree_files = read_tree(repo, tree_dir)
        except (GitError, tarfile.TarError, OSError) as e:
            print(f"release-check: cannot read the HEAD tree ({type(e).__name__})")
            return 2

        # R1 version
        ok, detail = check_version_file(os.path.join(tree_dir, "ext", "version.py"), version)
        add("PASS" if ok else "FAIL", "R1 version:", detail)

        # R2 changelog
        day = repo.out(
            "log", "-1", "--format=%cd", "--date=format-local:%Y-%m-%d", "HEAD", env_extra={"TZ": "UTC"}
        ).strip()
        try:
            with open(os.path.join(tree_dir, "CHANGELOG.md"), encoding="utf-8") as f:
                ok, detail = check_changelog(f.read(), version, day)
        except OSError:
            ok, detail = False, "CHANGELOG.md is not in the HEAD tree"
        add("PASS" if ok else "FAIL", "R2 changelog:", detail)

        # R3 branch and tree
        code, branch = repo.git("symbolic-ref", "--short", "-q", "HEAD", check=False)
        branch = branch.strip() if code == 0 else ""
        dirty = [x for x in repo.out("status", "--porcelain").splitlines() if x.strip()]
        problems = []
        if branch != "main":
            problems.append("not on branch main" if branch else "HEAD is detached")
        if dirty:
            problems.append(f"{len(dirty)} uncommitted or untracked paths")
        if problems:
            add("FAIL", "R3 git:", "; ".join(problems) + f" (HEAD {head[:7]})")
        else:
            add("PASS", "R3 git:", f"on branch main, working tree clean, HEAD {head[:7]}")

        # R4 tag
        code, _ = repo.git("rev-parse", "-q", "--verify", f"refs/tags/{tag}", check=False)
        exists = code == 0
        if args.expect_tag:
            if not exists:
                add("FAIL", "R4 tag:", f"{tag} does not exist")
            else:
                kind = repo.out("cat-file", "-t", f"refs/tags/{tag}").strip()
                target = repo.out("rev-parse", f"refs/tags/{tag}^{{commit}}").strip()
                if kind != "tag":
                    add("FAIL", "R4 tag:", f"{tag} is a lightweight tag; make it annotated (git tag -a)")
                elif target != head:
                    add("FAIL", "R4 tag:", f"{tag} does not point at HEAD")
                else:
                    add("PASS", "R4 tag:", f"{tag} is annotated and points at HEAD")
        elif exists:
            add("FAIL", "R4 tag:", f"{tag} already exists")
        else:
            add("PASS", "R4 tag:", f"{tag} does not exist yet")

        # R5 remotes
        remotes = [x for x in repo.out("remote").splitlines() if x.strip()]
        print(f"INFO R5 remotes: {len(remotes)} (this script never pushes)")

        # R6 identity and offsets
        problems = []
        code, local_email = repo.git("config", "--local", "user.email", check=False)
        if code != 0 or not is_noreply(local_email):
            problems.append("repo-local user.email is not a GitHub noreply address")
        # Local branches and tags only: remote-tracking branches hold Dependabot's commits, which
        # GitHub signs with its own committer address and which are never released as they are.
        # KNOWN_WEB_MERGES rows are skipped by their full commit id.
        rows = [x for x in repo.out("log", "--branches", "--tags", "--format=%H%x00%ae%x00%ce").splitlines() if x]
        bad_mail = count_bad_mail(rows)
        span, scope = offset_scope(repo, tag, args.since)
        bad_zone, checked = count_bad_zone(
            repo.out("log", "--format=%H %ad %cd", "--date=format:%z", span, "--").splitlines()
        )
        if bad_mail:
            problems.append(f"{bad_mail} of {len(rows)} commits carry an email that is not a GitHub noreply address")
        if bad_zone:
            problems.append(
                f"{bad_zone} of {checked} commits {scope} carry a local time zone offset; commit with TZ=UTC"
            )
        if args.expect_tag and exists:
            tagger = repo.out(
                "for-each-ref", f"refs/tags/{tag}", "--format=%(taggeremail)%00%(taggerdate:format:%z)"
            ).strip()
            mail, _, zone = tagger.partition("\0")
            if not is_noreply(mail):
                problems.append("the tag's tagger email is not a GitHub noreply address")
            if not is_utc(zone):
                problems.append("the tag carries a local time zone offset; tag with TZ=UTC")
        if problems:
            add("FAIL", "R6 identity:", "; ".join(problems))
        else:
            extra = "; the tag's tagger too" if args.expect_tag and exists else ""
            add(
                "PASS",
                "R6 identity:",
                f"repo-local user.email is a GitHub noreply address; every author and "
                f"committer email in {len(rows)} commits is one too; every date offset in the {checked} commits "
                f"{scope} is +0000{extra}",
            )

        # R7 tracked files. `ls-files -s` also gives each entry's mode: 160000 is a gitlink (a submodule,
        # or a nested repository such as an agent worktree added by `git add`), which the tree records as
        # a bare commit id that nobody can fetch.
        staged_all = [x for x in repo.out("ls-files", "-s", "-z").split("\0") if x]
        tracked, gitlinks = [], []
        for entry in staged_all:
            meta_part, _, path = entry.partition("\t")
            tracked.append(path)
            if meta_part.split(" ")[0] == "160000":
                gitlinks.append(path)
        missing = [f for f in REQUIRED_FILES if f not in tracked]
        bad = sorted(f for f in tracked if forbidden(f) and f not in gitlinks)

        def shown(paths):
            return ", ".join(
                [
                    f if re.match(r"^[A-Za-z0-9_./ -]{1,200}$", f) else "(a path with unusual characters)"
                    for f in sorted(paths)
                ][:20]
            )

        if missing or bad or gitlinks:
            parts = []
            if missing:
                parts.append("missing " + ", ".join(missing))
            if bad:
                parts.append(f"{len(bad)} of the forbidden kinds: " + shown(bad))
            if gitlinks:
                parts.append(
                    f"{len(gitlinks)} gitlinks (a submodule or a nested repository, mode 160000): " + shown(gitlinks)
                )
            add("FAIL", "R7 tracked files:", "; ".join(parts))
        else:
            add("PASS", "R7 tracked files:", ", ".join(REQUIRED_FILES) + " present; nothing of the forbidden kinds")

        # R8 gitleaks
        exe = shutil.which("gitleaks")
        if exe is None:
            add("FAIL", "R8 secrets:", "gitleaks is not installed (brew install gitleaks)")
        else:
            try:
                ver = (
                    subprocess.run(
                        [exe, "version"], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL
                    )
                    .stdout.strip()
                    .splitlines()
                )
                ver = ver[0] if ver and re.match(r"^v?[0-9][0-9A-Za-z.+-]{0,30}$", ver[0]) else "(unknown version)"
            except (OSError, subprocess.TimeoutExpired):
                ver = "(unknown version)"
            ok1, f1, e1 = run_gitleaks(exe, ["dir", tree_dir], report_dir, tree_dir=tree_dir + os.sep)
            ok2, f2, e2 = run_gitleaks(exe, ["git", repo_path, "--log-opts=--all"], report_dir)
            if ok1 and ok2:
                add("PASS", "R8 secrets:", f"gitleaks {ver.lstrip('v')} found nothing in the HEAD tree or the history")
            else:
                parts = []
                if not ok1:
                    parts.append("HEAD tree: " + (", ".join(f1[:20]) or e1))
                if not ok2:
                    parts.append("history: " + (", ".join(f2[:20]) or e2))
                add("FAIL", "R8 secrets:", "gitleaks found something (" + "; ".join(parts) + ")")

        # R9 denylist
        if not args.denylist:
            add("SKIP", "R9 personal details:", "no --denylist given (run it before tagging)")
        else:
            base, words = scope_base(repo, tag, args.since)
            hits = denylist_hits(repo, tree_dir, tree_files, entries, base)
            accepted = sum(1 for _, ok in entries if ok)
            scope = f"only in the commits {words}" if base else "in the whole history"
            if hits:
                add("FAIL", "R9 personal details:", "; ".join(hits))
            else:
                add(
                    "PASS",
                    "R9 personal details:",
                    f"{len(entries)} denylist entries, 0 hits in the HEAD tree, "
                    "commit metadata and history" + (f" ({accepted} history-ok: searched {scope})" if accepted else ""),
                )

        # R10 modes
        scripts, not_exec = script_modes(repo, tree_dir)
        if not_exec:
            add(
                "FAIL",
                "R10 modes:",
                f"{len(not_exec)} scripts are not executable in the index: "
                + ", ".join(not_exec)
                + " (git update-index --chmod=+x)",
            )
        else:
            add("PASS", "R10 modes:", f"{scripts} scripts are executable in the index")

        # R11 images, R12 deploy templates, R13 commit ids, R14 the .mcpb bundle
        add_results(
            add,
            (
                ("R11 images:", check_images(tree_dir, version)),
                ("R12 templates:", check_templates(tree_dir, version)),
                ("R13 commit ids:", check_commit_ids(repo, tree_dir, tree_files)),
                ("R14 bundle:", check_bundle(tree_dir, version)),
            ),
        )
    except GitError as e:
        print(f"release-check: a git command failed ({e})")
        return 2
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    if "FAIL" in results:
        print("RESULT: FAIL")
        return 1
    if "SKIP" in results:
        print("RESULT: NOT READY")
        return 1
    if args.expect_tag:
        print(f"RESULT: PASS ({tag} is annotated on HEAD; ready to push the tag)")
    else:
        print(f"RESULT: PASS (ready to tag {tag})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
