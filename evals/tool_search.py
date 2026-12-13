"""The keyword search behind the runner's ToolSearch fake: deferred tools found by their names and descriptions.

search(query, tools, max_results) returns the names of the matching tools, best first:
- "select:<name>[,<name>...]" names tools exactly (case ignored), in the order given; unknown names are skipped.
- Any other query is a keyword search. Each word of the query is matched against each tool's name (split at
  "_" and at capitals, weighted NAME_WEIGHT times) and description, and the tools are ranked by BM25 (k1 1.2,
  b 0.75), the usual ranking of a keyword search: a word few tools carry counts more than one most tools carry
  ("get", "data"). Words are lower-cased and a plural "s" or "ies" is cut, so "activities" finds "activity".
  A query word that is a tool's whole name puts that tool first. "+word" requires the word in the tool's name.
  Only tools that match at least one word are returned, at most max_results (default DEFAULT_MAX_RESULTS),
  ties in the tools' own order.

claude.ai's own tool search is not public; this one is a plain, deterministic keyword search, so an eval with
deferred tools measures whether the model finds a tool by searching, not by an exact name only.

Standard library only. Pure functions.
"""

from __future__ import annotations

import math
import re

DEFAULT_MAX_RESULTS = 5
MAX_RESULTS_CAP = 20
NAME_WEIGHT = 3
K1 = 1.2
B = 0.75

_CAMEL = re.compile(r"([a-z0-9])([A-Z])")
_WORD = re.compile(r"[a-z0-9]+")


def stem(word: str) -> str:
    """A plural cut off: "activities" -> "activity", "workouts" -> "workout"; "ss" endings stay ("stress")."""
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def words(text: str) -> list[str]:
    """The search words of a text: split at non-letters and at capitals ("ArtifactData" -> artifact, data),
    lower-cased, stemmed."""
    return [stem(w) for w in _WORD.findall(_CAMEL.sub(r"\1 \2", text or "").lower())]


def _limit(max_results) -> int:
    try:
        n = int(max_results)
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_MAX_RESULTS
    return min(max(n, 1), MAX_RESULTS_CAP)


def _select(query: str, names: list[str]) -> list[str]:
    by_lower = {n.lower(): n for n in names}
    out: list[str] = []
    for want in query.split(":", 1)[1].split(","):
        name = by_lower.get(want.strip().lower())
        if name and name not in out:
            out.append(name)
    return out


def search(query: str, tools: list[dict], max_results=None) -> list[str]:
    """The names of the tools in `tools` ({"name", "description"} dicts, in their own order) that `query` finds,
    best first (see the module docstring)."""
    query = (query or "").strip()
    if query.lower().startswith("select:"):
        return _select(query, [str(t.get("name") or "") for t in tools])
    limit = _limit(DEFAULT_MAX_RESULTS if max_results is None else max_results)
    return rank(query, tools)[:limit]


def rank(query: str, tools: list[dict]) -> list[str]:
    """Every tool a keyword `query` matches, best first, with no cap: search() without max_results (the findability
    lint, evals/findability.py, reads a tool's place in it)."""
    query = (query or "").strip()
    names = [str(t.get("name") or "") for t in tools]
    required = {w for raw in query.split() if raw.startswith("+") for w in words(raw[1:])}
    wanted = [w for raw in query.split() for w in words(raw.lstrip("+"))]
    exact = {raw.lstrip("+").strip(",.").lower() for raw in query.split()}
    if not wanted:
        return []
    docs = []
    for t, name in zip(tools, names):
        in_name = words(name)
        docs.append((name, set(in_name), in_name * NAME_WEIGHT + words(str(t.get("description") or ""))))
    n = len(docs)
    avg = sum(len(d[2]) for d in docs) / n if n else 0.0
    df = {w: sum(1 for d in docs if w in d[2]) for w in set(wanted)}
    scored = []
    for order, (name, name_words, doc) in enumerate(docs):
        if not required <= name_words:
            continue
        score = 0.0
        for w in wanted:
            tf = doc.count(w)
            if not tf:
                continue
            idf = math.log(1 + (n - df[w] + 0.5) / (df[w] + 0.5))
            score += idf * tf * (K1 + 1) / (tf + K1 * (1 - B + B * len(doc) / avg))
        if name.lower() in exact:
            score += 1000.0
        if score > 0:
            scored.append((-score, order, name))
    return [name for _, _, name in sorted(scored)]
