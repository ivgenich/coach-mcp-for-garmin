"""text-scan and claims: no hidden characters in the tracked files, Grafana dashboards without the stack's
ids, and no medical or diagnosis wording in the fixed texts the server sends.
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import unicodedata

from cichecks.common import (
    ROOT,
    finish,
    git_files,
    read,
    say,
)


# Grafana dashboards: exported JSON must not carry the stack's address or data source uids.
DASHBOARDS_GLOB = ("dashboards/grafana/", ".json")
DASHBOARD_UID_RE = re.compile(r"^\$\{DS_[A-Z0-9_]+\}$")
# Characters text-scan refuses besides the Cc/Cf/Zl/Zp/Co/Cs categories: none today.
ALLOWED_CONTROLS = {"\t", "\n"}


def dashboard_problems(rel: str, text: str) -> list[str]:
    """A Grafana dashboard export names no grafana.net address and no uid but a ${DS_*} variable."""
    problems = []
    for n, line in enumerate(text.split("\n"), 1):
        if "grafana.net" in line.lower():
            problems.append(f"{rel}:{n}: names a grafana.net address; export the dashboard for sharing (no stack URL)")
    try:
        data = json.loads(text)
    except ValueError as e:
        return problems + [f"{rel}: not valid JSON ({e.msg} at line {e.lineno})"]
    stack = [data]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            for key, value in node.items():
                if (
                    key == "uid"
                    and value is not None
                    and not (isinstance(value, str) and DASHBOARD_UID_RE.fullmatch(value))
                ):
                    problems.append(f"{rel}: a uid that is not a ${{DS_*}} data source variable: {value!r}"[:200])
                stack.append(value)
        elif isinstance(node, list):
            stack.extend(node)
    return problems


def cmd_text_scan(args) -> int:
    problems, binary, scanned = [], 0, 0
    try:
        files = git_files()
    except (OSError, subprocess.CalledProcessError) as e:
        return finish("text-scan", [f"git ls-files failed: {e}"])
    for rel in files:
        path = os.path.join(ROOT, rel)
        if not os.path.isfile(path) or os.path.islink(path):
            continue
        with open(path, "rb") as f:
            data = f.read()
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            binary += 1
            continue
        if "\0" in text:
            binary += 1
            continue
        scanned += 1
        if (
            rel.startswith(DASHBOARDS_GLOB[0])
            and rel.endswith(DASHBOARDS_GLOB[1])
            and "/" not in rel[len(DASHBOARDS_GLOB[0]) :]
        ):
            problems += dashboard_problems(rel, text)
        for n, line in enumerate(text.split("\n"), 1):
            for col, ch in enumerate(line, 1):
                if ch not in ALLOWED_CONTROLS and unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp", "Co", "Cs"):
                    name = unicodedata.name(ch, "control character")
                    problems.append(
                        f"{rel}:{n}:{col}: U+{ord(ch):04X} {name}; write it as an escape such as \\u{ord(ch):04x}"
                    )
    say(f"text-scan: {scanned} text files scanned, {binary} binary files skipped")
    return finish("text-scan", problems[:50] + ([f"... and {len(problems) - 50} more"] if len(problems) > 50 else []))


# --- claims: no medical or diagnosis wording in the texts the server sends ------------------------------
# The server is a wellness tool: its fixed texts name no disease, judge nothing "abnormal", diagnose nothing,
# score no injury risk and advise no clinical action. Sending someone to a doctor is the one medical step a
# text may take (the red-flag referral, the pain cap's "see a physiotherapist or doctor"), so "doctor",
# "emergency", "symptom" and the check-in's symptom words (fever, aches, chest) are not on the list, nor
# "illness" and "injury" alone: the IOC 2022 groups ("illness symptoms") and the athlete's own "pain or
# injuries" stay wellness words; naming a condition or scoring an injury risk does not.
#
# What is linted (texts are found from the code, so a new text is linted without a list to update):
# - every string literal of every module of ext/ but its tests (ext/tests/): tool descriptions and
#   docstrings, server instructions, answer and advice texts, error texts and the /setup and consent pages
#   are all literals there; an f-string is one text, its {fields} left out;
#   a string built with + from literals (and f-strings) is one text too, as is implicit concatenation;
# - the files under CLAIMS_DIRS (the recipes: the coach Project and the morning report), the skills the server
#   serves (CLAIMS_SKILLS: ext/skills/<name>/SKILL.md) and CLAIMS_FILES, whole.
# ext/tests/test_deep_config_matrix.py lints what a served server lists too (instructions, every tool's
# description and input schema, upstream's included) where upstream garmin_mcp is installed.
CLAIMS_EXT = "ext/"
CLAIMS_SKIP = ("ext/tests/",)
CLAIMS_DIRS = ("recipes/",)
CLAIMS_SKILLS = re.compile(r"^ext/skills/[^/]+/SKILL\.md$")
CLAIMS_FILES = ("server.json",)
# (what it is, pattern). A space in a pattern matches any run of spaces, newlines and hyphens; each pattern
# matches whole words only, case ignored, and never a command-line flag ("--diagnose" names a sign-in check).
CLAIMS_TERMS: tuple[tuple[str, str], ...] = (
    # Diagnosis and judging a value as clinical.
    ("diagnosis", r"diagnos(?:e|es|ed|ing|is|tic|tics)"),
    ("diagnosis", r"abnormal(?:ly|ity|ities)?"),
    ("diagnosis", r"patholog\w*"),
    ("diagnosis", r"clinical(?:ly)?|clinicians?"),
    # "medical" but in a referral ("seek medical care", "medical help"), the one medical step a text may take.
    ("diagnosis", r"medically|medical(?! (?:care|help|attention|check))"),
    ("diagnosis", r"(?:health|heart) (?:conditions?|problems?|issues?)"),
    ("diagnosis", r"signs? of (?:an? )?(?:illness|disease|infection|injury|sickness|overtraining|overreaching)"),
    # Reading a value or a feeling as an illness or injury ("can mean an illness", "suggests an infection",
    # "this means you are ill"); not "indicates ill-fitting shoes".
    (
        "diagnosis",
        r"(?:means?|indicat(?:es?|ing)|suggest(?:s|ing)?|points? to) (?:an? |(?:that )?you(?:'re| are) )?"
        r"(?:illness|injury|infection|sick(?:ness)?|ill(?!-))",
    ),
    # Saying the athlete is or gets sick; not the athlete's own state as a condition ("if you feel sick, skip
    # training", "if you're getting sick"): that is advice on what they report.
    (
        "diagnosis",
        r"(?<!\bif\s)(?<!\bif\syou\s)(?<!\bif\syou\sare\s)(?<!\bif\syou're\s)"
        r"(?:getting|be|are|being|you're|you are|feel|feeling|fall|falling) sick|coming down with",
    ),
    # Garmin's own training status "overreaching" is a label the server reports as given; calling the athlete
    # overreached is a finding.
    ("diagnosis", r"overtrain(?:ed|ing)|overreached|(?:probably|likely|be|are|you're|getting|been) overreaching"),
    # "No sign of illness" ("not a sign of illness", "isn't a sign of illness") is clinical reassurance: a negation
    # does not clear it (CLAIMS_NO_NEGATION).
    (
        "reassurance",
        r"(?:no|not|not any|without|never|nothing|\w+n['\u2019]t) (?:\w+ )?(?:signs?|evidence|indication) of (?:an? )?"
        r"(?:illness|disease|infection|injury|sickness|overtraining|overreaching)",
    ),
    # Disease and condition names.
    ("condition", r"diseases?|disorders?|syndromes?|infections?|infected|viral|virus(?:es)?|covid(?: 19)?"),
    ("condition", r"flu|influenza|pneumonia|bronchitis|asthma(?:tic)?|myocarditis|cancer"),
    # "cardiac drift" is the exercise term for heart-rate drift (upstream's get_activity_fit_data uses it).
    (
        "condition",
        r"arrhythmi\w*|irregular heart ?(?:rhythms?|beats?)|a ?fib|atrial fibrillation|tachycardia|bradycardia|"
        r"cardiac(?! drift)|heart attacks?",
    ),
    # "a cold" the illness, not the adjective: "a cold morning", "a cold, wet run".
    (
        "condition",
        r"blood pressure|dehydrat\w*|inflam\w*|(?:a|the) (?:head |chest |common )?cold(?! \w)"
        r"(?!,\s*\w+(?: \w+)? (?:run|ride|swim|walk|morning|day|night|evening|session|start|pool|water|"
        r"weather|wind|race|week|lake|sea)s?\b)",
    ),
    ("condition", r"hypertension|hypotension|diabet(?:es|ic)|apn(?:o)?ea|insomnia|depression"),
    ("condition", r"an(?:a)?emi(?:a|c)|concussions?|fractures?|tend(?:i|o)nitis|tendinopathy|sprains?"),
    # An injury-risk score or prediction.
    ("injury risk", r"injur(?:y|ies) (?:risks?|scores?|predictions?|probability|likelihood|prevention)"),
    ("injury risk", r"(?:risk|chance|likelihood|odds|probability) of (?:an? )?injur(?:y|ies|ed)"),
    ("injury risk", r"(?:predict|prevent)\w* (?:an? |your )?injur(?:y|ies)|injury prone"),
    # A clinical action.
    ("clinical action", r"treatments?|treat (?:the |your |an? |this )?(?:pain|injury|illness|conditions?|symptoms?)"),
    ("clinical action", r"prescri(?:be|bed|bes|bing|ptions?)|medications?|medicines?|drugs?|dosages?"),
    ("clinical action", r"ibuprofen|paracetamol|acetaminophen|painkillers?|antibiotics?|nsaids?"),
    ("clinical action", r"therap(?:y|ies|eutic)|cur(?:e|es|ed|ing)|rehab(?:ilitation)?|surg(?:ery|ical)"),
)
# Hebrew (the evals' red-flag corpus speaks it; no fixed text does yet): stems, matched inside words, since
# Hebrew joins its prefixes (and, the, to, from) to the word.
CLAIMS_TERMS_HE: tuple[tuple[str, str], ...] = (
    ("diagnosis", "אבח[נוןי]"),  # diagnosis, to diagnose
    ("diagnosis", r"לא תקינ|(?<!בדיקה\s)(?<!עזרה\s)רפואי"),  # abnormal; medical, but in "medical check" or "help"
    ("condition", "מחל(?:ה|ות|ת)|תסמונ|זיהום"),  # disease, syndrome, infection
    ("condition", r"(?<!בית[\s-])(?<!בית[\s-]ה)חול(?:ה|ים|ות)"),  # sick (ill); not "בית חולים", hospital, a referral
    ("injury risk", "סיכון ל?פציע"),  # injury risk
    ("clinical action", "תרופ|טיפול רפואי"),  # medication, medical treatment
)
# A hit right after a negation passes: "not medical advice", "never a diagnosis", "no injury-risk score". Only
# the word right before, or with one small word between ("not a", "is not for"), so "do not ignore an abnormal
# value" still fails. In Hebrew the adjective follows its noun ("לא ייעוץ רפואי", not medical advice), so any
# one word may stand between.
CLAIMS_NEGATION = re.compile(
    r"\b(?:not|no|never|nor|without|cannot|\w+n['\u2019]t)[\s-]+(?:(?:a|an|the|any|be|is|are|to|for|of)[\s-]+)?$"
    r"|(?<![\u0590-\u05ff])(?:לא|אין|בלי|ללא|אינו|אינה|אינם|אינן)[\s-]+(?:[\u0590-\u05ff]+[\s-]+)?$",
    re.IGNORECASE,
)
# The texts that may use a listed word, each with the reason. Prefer rewording a text to a new entry here. An
# entry that allows nothing any more fails the check, so it gets removed.
# None is needed today: the red-flag referral ("That symptom needs a doctor's check ... call your local emergency
# number now") uses no listed word; the disclaimers ("Training guidance, not medical advice.", "never a
# diagnosis") pass by their negation; the IOC 2022 symptom groups are named by body region ("nose and throat",
# "chest, fever or aches"), and the recipes cite the consensus as "illness in athletes", which is not listed.
# An entry is (the exact words allowed, why), e.g.
#     ("chest pain or pressure", "the red-flag list the referral answers: symptoms the athlete names, not a finding"),
CLAIMS_ALLOW: tuple[tuple[str, str], ...] = ()
# The kinds a negation does not clear: "no sign of illness" reassures about a condition, it does not decline one.
CLAIMS_NO_NEGATION = frozenset({"reassurance"})


def claims_pattern(pattern: str) -> str:
    return pattern.replace(" ", r"[\s-]+")


CLAIMS_RE = [
    (what, re.compile(r"(?<!--)\b(?:" + claims_pattern(p) + r")\b", re.IGNORECASE)) for what, p in CLAIMS_TERMS
] + [(what, re.compile(claims_pattern(p))) for what, p in CLAIMS_TERMS_HE]


def claims_hits(text: str, used: set[int] | None = None) -> list[tuple[int, str, str]]:
    """[(offset, word, what)] of each listed word in `text` that no negation and no CLAIMS_ALLOW entry covers;
    the index of each allowlist entry that covered something goes into `used`."""
    for i, (allowed, _) in enumerate(CLAIMS_ALLOW):
        allow = r"[\s-]+".join(re.escape(word) for word in allowed.split())
        text, n = re.subn(allow, lambda m: " " * len(m.group(0)), text, flags=re.IGNORECASE)
        if n and used is not None:
            used.add(i)
    hits = []
    for what, rx in CLAIMS_RE:
        for m in rx.finditer(text):
            if what in CLAIMS_NO_NEGATION or not CLAIMS_NEGATION.search(text[: m.start()]):
                hits.append((m.start(), m.group(0), what))
    # One hit per span: a word inside a longer hit ("overtraining" in "signs of overtraining") is not repeated.
    out: list[tuple[int, str, str]] = []
    for start, word, what in sorted(hits, key=lambda h: (h[0], -len(h[1]))):
        if out and start + len(word) <= out[-1][0] + len(out[-1][1]):
            continue
        out.append((start, word, what))
    return out


def claims_problems(where: str, text: str, line: int = 1, used: set[int] | None = None) -> list[str]:
    """One line per hit: where:line: the word, what it is, and the text around it."""
    out = []
    for offset, word, what in claims_hits(text, used):
        n = line + text.count("\n", 0, offset)
        around = " ".join(text[max(0, offset - 50) : offset + len(word) + 50].split())
        out.append(f"{where}:{n}: {word!r} ({what}): ...{around}...")
    return out


def claims_joined(node: ast.AST) -> list[ast.AST] | None:
    """The string leaves of a chain of + (literals and f-strings only), left to right; None when it is no such
    chain."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = claims_joined(node.left), claims_joined(node.right)
        return None if left is None or right is None else left + right
    if isinstance(node, ast.JoinedStr) or (isinstance(node, ast.Constant) and isinstance(node.value, str)):
        return [node]
    return None


def claims_fstring_text(node: ast.JoinedStr) -> str:
    return " ".join(v.value for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str))


def claims_literals(source: str) -> list[tuple[int, str]]:
    """[(line, text)] of every string literal of a Python module, docstrings included; an f-string is one text
    with its fields left out, and so is a chain of literals joined with + (implicit concatenation is one literal
    already)."""
    tree = ast.parse(source)
    parts = set()
    texts = []
    for node in ast.walk(tree):
        leaves = claims_joined(node) if isinstance(node, ast.BinOp) else None
        if leaves and id(node) not in parts:
            text = "".join(claims_fstring_text(v) if isinstance(v, ast.JoinedStr) else v.value for v in leaves)
            texts.append((node.lineno, text))
            for sub in ast.walk(node):
                parts.add(id(sub))
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr) and id(node) not in parts:
            texts.append((node.lineno, claims_fstring_text(node)))
            parts.update(id(v) for v in node.values)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in parts:
            texts.append((node.lineno, node.value))
    return sorted(texts)


def claims_sources(files: list[str]) -> list[str]:
    """The files the claims check reads, of `files` (git's list)."""
    return [
        rel
        for rel in files
        if (rel.startswith(CLAIMS_EXT) and rel.endswith(".py") and not rel.startswith(CLAIMS_SKIP))
        or rel.startswith(CLAIMS_DIRS)
        or CLAIMS_SKILLS.match(rel)
        or rel in CLAIMS_FILES
    ]


def claims_file_problems(rel: str, text: str, used: set[int]) -> list[str]:
    if not rel.endswith(".py"):
        return claims_problems(rel, text, 1, used)
    try:
        literals = claims_literals(text)
    except SyntaxError as e:
        return [f"{rel}: does not parse ({e.msg}, line {e.lineno})"]
    return [p for line, literal in literals for p in claims_problems(rel, literal, line, used)]


def cmd_claims(args) -> int:
    try:
        files = claims_sources(git_files())
    except (OSError, subprocess.CalledProcessError) as e:
        return finish("claims", [f"git ls-files failed: {e}"])
    problems: list[str] = []
    used: set[int] = set()
    for rel in files:
        path = os.path.join(ROOT, rel)
        if os.path.isfile(path) and not os.path.islink(path):
            problems += claims_file_problems(rel, read(path), used)
    for i, (text, _) in enumerate(CLAIMS_ALLOW):
        if i not in used:
            problems.append(f"CLAIMS_ALLOW allows {text!r}, which no text uses any more: remove the entry")
    say(f"claims: {len(files)} files read, {len(CLAIMS_TERMS) + len(CLAIMS_TERMS_HE)} word patterns")
    return finish("claims", problems)
