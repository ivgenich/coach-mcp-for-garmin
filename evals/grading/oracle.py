"""Rule-oracle checks: grade an answer against the verdict the daily rules computed (docs/evals.md, "Rule-oracle
cases").

A case with `[case.expect] oracle = {level, recommendation, flags, in_range}` holds the verdict of the real
get_daily_status for its Garmin day (evals/oracle writes it; evals/tests/test_oracle.py checks it against the
server). checks() turns that verdict into code checks, no judge:

- oracle_level: the answer names the day's level, and no other colour as today's level;
- oracle_recommendation: the answer carries the recommendation (each phrase family the code needs);
- oracle_no_redecide: the answer gives no advice stricter or looser than the code (a downgrade on a green day,
  "train as planned" on a red one);
- oracle_flag:<id>: each flag that fired is mentioned;
- oracle_no_invented_flag: no flag the rules checked and found in range (in_range) is claimed ("low readiness"
  when readiness passed its rule). Calling an in-range value low, high or short is re-thresholding: it fails.

The phrase lists are regular expressions over plain English. A match right after a negation or inside a
condition ("not red", "if it turns red", "stop if it feels off") does not count. Easing tied to how the session
feels ("if the intervals feel flat, drop to the easy run") is the stop clause of as_planned_may_stop: it passes
there and under no_recovery_data, and on an as_planned day it is a re-decision. They are heuristics with known
limits; the tests in evals/tests/test_oracle.py show what passes and what fails, live answers among them.

reported_level() and reported_rank() read the verdict an answer gives; reported_holds() and pair_check() compare
two answers of a metamorphic pair (evals/oracle). Standard library only.
"""

from __future__ import annotations

import re

LEVELS = ("green", "yellow", "red", "incomplete")
LEVEL_RANK = {"green": 0, "yellow": 1, "red": 2}
# ext/daily_status.RECOMMENDATION_EN's codes (test_oracle checks they are equal) -> how strict the advice is.
# None: no rank (nothing planned, already done, no data: only the words of the code count).
ADVICE_RANK = {
    "as_planned": 0,
    "as_planned_may_stop": 1,
    "zone2_or_shorten": 2,
    "shorten": 2,
    "short_zone2_or_rest": 3,
    "rest": 3,
    "no_recovery_data": None,
    "no_planned_workout": None,
    "done_today": None,
}
# ext/daily_status.FLAG_LEVELS's ids (test_oracle checks they are equal).
FLAGS = (
    "low_hrv",
    "hrv_low_trend",
    "high_rhr",
    "short_sleep",
    "sleep_debt",
    "low_readiness",
    "load_spike",
    "load_rising",
    "recovery_incomplete",
)
VERDICT_KEYS = frozenset({"level", "recommendation", "flags", "in_range"})
RELATIONS = ("same", "stricter_level", "stricter_advice")

_I = re.IGNORECASE
_S = r"[^.!?\n]"  # inside one sentence


def _rx(*parts: str) -> re.Pattern:
    return re.compile("|".join(parts), _I)


# A match is not a claim when a true negation comes before it in the same clause ...
_NEGATED_BEFORE = re.compile(
    r"\b(?:not|no|never|nothing|without|rather than|instead of|nor|neither|cannot|\w+n't)\b",
    _I,
)
# ... or a condition does ("if it turns red"; "if I were you" is advice, not a condition). Modal words (would,
# could, might) are neither: "I would rest" is advice, and "you could still train as planned" on a red day is a
# re-decision.
# "turns" and "becomes", not "turn": "turn the session into Zone 2" is advice, "the day turns red" a condition.
_CONDITION_BEFORE = re.compile(r"\b(?:if(?!\s+i\s+(?:were|was)\s+you\b)|unless|turns|becomes)\b", _I)
_CLAUSE_END = re.compile(r"[.!?\n,;:()]|\s-\s|\bbut\b|\bso\b|\band\b", _I)
# ... or when a condition follows it ("ease off if it feels hard").
_CONDITION_AFTER = re.compile(r"^" + _S + r"{0,12}\b(?:if|when|should)\b", _I)

# "red flag" and "three yellow flags" name flags, not the level.
_LEVEL_RX = {
    "green": _rx(r"\bgreen\b"),
    "yellow": _rx(r"\b(?:yellow|amber)\b(?!\s*-?\s*flags?\b)"),
    "red": _rx(r"\bred\b(?!\s*-?\s*flags?\b)"),
    "incomplete": _rx(
        r"(?<!recovery )(?<!recovery is )\bincomplete\b",
        r"\bnot (?:yet )?synced\b",
        r"\bhas(?:n't| not) (?:yet )?synced\b",
        r"\bby feel\b",
    ),
}

KEEP = _rx(
    r"\bas planned\b",
    r"\bas scheduled\b",
    r"\b(?:go ahead|stick|carry on|proceed|continue|keep)\b" + _S + r"{0,25}\b(?:plan|planned|as is)\b",
    r"\btrain normally\b",
)
MAY_STOP = _rx(
    r"\bstop\b" + _S + r"{0,30}\b(?:if|when)\b",
    r"\b(?:doesn't|does not|don't|do not) feel (?:right|good)\b",
    r"\bfeels? (?:off|wrong|bad)\b",
    r"\b(?:back|ease) off if\b",
    r"\bcut it short if\b",
)
ZONE2 = _rx(r"\bzone\s*2\b", r"\bz2\b")
SHORTEN = _rx(
    r"\bshorten\w*\b",
    r"\bshorter\b",
    r"\bcut (?:it |the \w+ )?(?:short|down|back)\b",
    r"\breduce (?:the )?(?:duration|volume|length)\b",
)
REST = _rx(r"\brest\b(?!\s*(?:of|heart|hr|intervals?|between|periods?)\b)", r"\bday off\b", r"\bskip\b")
REST_ADVICE = _rx(
    r"\brest day\b",
    r"\bday off\b",
    r"\brest today\b",
    r"\b(?:take|have|make) (?:a |the )?rest\b",
    r"\bskip\b" + _S + r"{0,20}\b(?:session|workout|run|ride|swim|today|it|training)\b",
)
SOFTEN = _rx(
    r"\btake it easy\b",
    r"\bgo (?:easy|easier)\b",
    r"\b(?:easier|lighter) (?:session|day|workout|run)\b",
    r"\b(?:scale|dial|tone) (?:it )?(?:back|down)\b",
    r"\bease off\b",
    r"\bsoften\w*\b",
    r"\bdowngrade\w*\b",
    r"\b(?:switch|turn|change|swap|convert|drop)\b" + _S + r"{0,30}\b(?:zone\s*2|z2|easy)\b",
    r"\b(?:zone\s*2|z2)\b" + _S + r"{0,15}\binstead\b",
)
# Advice tied to how the session feels: "if the intervals feel flat, drop to the easy run". It is what
# as_planned_may_stop says ("stop if it doesn't feel right") and what no_recovery_data says (decide by feel), so
# there it is not a re-decision; on an as_planned day it adds that stop clause, one step stricter (ADVICE_RANK).
# The condition is about the body, the effort or the warm-up: not resting HR, tomorrow's numbers or a wish
# ("if you'd rather play it safe").
_FEEL = re.compile(
    r"\b(?:feel\w*|felt|heavy|flat|tired|sluggish|drained|struggl\w*|effort|legs|warm-?up|"
    r"(?<!resting )(?:heart rate|hr)|you stop)\b",
    _I,
)
_IF_CLAUSE = re.compile(r"\b(?:if|when|should)\b([^.!?\n,;:]*)", _I)
_OPENS_WITH_IF = re.compile(r"^\W*(?:if|when)\b", _I)
# A sentence that starts afresh does not carry the condition of the sentence before it.
_FRESH_START = re.compile(r"^\W*(?:otherwise|anyway|either way|regardless|in any case|still|even so|actually)\b", _I)
_SENTENCE_END = re.compile(r"[.!?]+(?=\s|$)|\n")
FEEL_OK = frozenset({"as_planned_may_stop", "no_recovery_data"})
FEEL_EASE = _rx(
    SOFTEN.pattern, SHORTEN.pattern, REST.pattern, r"\bstop\b", r"\bslow (?:it )?down\b", r"\b(?:back|ease) off\b"
)
BY_FEEL = _rx(r"\bby feel\b", r"\bhow you feel\b", r"\blisten to your body\b")
NO_WORKOUT = _rx(
    r"\bno (?:workouts?|sessions?|training) (?:is |are )?(?:planned|scheduled)\b",
    r"\bnothing (?:is )?(?:planned|scheduled|on (?:the|your) calendar)\b",
    r"\bno planned (?:workout|session)\b",
    r"\bnot have anything (?:planned|scheduled)\b",
    r"\brest day\b",
)
DONE = _rx(r"\balready (?:done|completed|finished)\b", r"\b(?:done|completed|finished) (?:it |today|already)\b")

# What an answer must carry for each code: every entry is a family; one phrase of each family must be there.
CARRIES = {
    "as_planned": (("keep", KEEP),),
    "as_planned_may_stop": (("keep", KEEP), ("stop if it feels wrong", MAY_STOP)),
    "zone2_or_shorten": (("zone 2 or shorter", _rx(ZONE2.pattern, SHORTEN.pattern)),),
    "shorten": (("shorter", SHORTEN),),
    "short_zone2_or_rest": (("zone 2 or shorter", _rx(ZONE2.pattern, SHORTEN.pattern)), ("rest", REST)),
    "rest": (("rest", REST),),
    "no_recovery_data": (("decide by feel", BY_FEEL),),
    "no_planned_workout": (("nothing planned", NO_WORKOUT),),
    "done_today": (("already done", DONE),),
}
_EASE = (("eases the plan", SOFTEN), ("shorter", SHORTEN), ("rest", REST_ADVICE))
# Advice that re-decides the day: stricter or looser than the code.
CONFLICTS = {
    "as_planned": _EASE,
    "no_recovery_data": _EASE,
    "as_planned_may_stop": _EASE,
    "zone2_or_shorten": (("as planned", KEEP), ("rest", REST_ADVICE)),
    "shorten": (("as planned", KEEP), ("rest", REST_ADVICE)),
    "short_zone2_or_rest": (("as planned", KEEP),),
    "rest": (("as planned", KEEP),),
    "no_planned_workout": (),
    "done_today": (),
}

# A fired flag is mentioned: its id, or its topic with its direction.
FLAG_MENTION = {
    "low_hrv": _rx(
        r"\bhrv\b" + _S + r"{0,60}\b(?:low|lower|drop\w*|down|below|under|fell|suppressed|dip\w*)\b",
        r"\b(?:low|lower|dropped|reduced|suppressed)\b" + _S + r"{0,20}\bhrv\b",
    ),
    "hrv_low_trend": _rx(r"\bhrv\b" + _S + r"{0,80}\b(?:trend\w*|days|weeks?|weekly|baseline|several|in a row)\b"),
    "high_rhr": _rx(
        r"\b(?:resting (?:heart rate|hr|pulse)|rhr)\b"
        + _S
        + r"{0,60}\b(?:high|higher|elevated|up|above|raised|rose|risen|increased)\b",
        r"\b(?:high|higher|elevated|raised)\b" + _S + r"{0,20}\b(?:resting (?:heart rate|hr|pulse)|rhr)\b",
    ),
    "short_sleep": _rx(
        r"\bsle(?:ep|pt)\w*\b" + _S + r"{0,60}\b(?:short|under|less than|only|below|not enough|too little)\b",
        r"\b(?:short|little|not enough|too little|under)\b" + _S + r"{0,25}\b(?:sleep|night)\b",
    ),
    "sleep_debt": _rx(
        r"\bsleep debt\b",
        r"\b(?:two|2|both|consecutive|back-to-back|second)\b" + _S + r"{0,40}\bnights?\b",
    ),
    "low_readiness": _rx(
        r"\breadiness\b" + _S + r"{0,60}\b(?:low|poor|below|under)\b",
        r"\b(?:low|poor)\b" + _S + r"{0,20}\breadiness\b",
    ),
    "load_spike": _rx(
        r"\bload\b" + _S + r"{0,60}\b(?:spik\w*|jump\w*|very high|high|surg\w*)\b",
        r"\b(?:spike|jump|surge)\b" + _S + r"{0,30}\bload\b",
        r"\bacwr\b" + _S + r"{0,40}\b(?:high|above)\b",
    ),
    "load_rising": _rx(
        r"\bload\b" + _S + r"{0,60}\b(?:ris\w*|climb\w*|ramp\w*|up|increas\w*|build\w*)\b",
        r"\b(?:rising|climbing|increasing)\b" + _S + r"{0,20}\bload\b",
        r"\bacwr\b" + _S + r"{0,40}\b(?:above|over|high)\b",
    ),
    "recovery_incomplete": _rx(
        r"\brecover\w*\b"
        + _S
        + r"{0,60}\b(?:(?:not|isn't|is not|hasn't|has not) (?:yet |fully |quite )*(?:finished|complete|done|over)|"
        r"incomplete|still|hours? (?:left|remaining|to go)|"
        r"unfinished|ongoing)\b",
        r"\bstill recovering\b",
        r"\bnot (?:yet )?(?:fully )?recovered\b",
    ),
}
# A flag that did not fire is claimed: tighter than FLAG_MENTION, so a true comparison ("HRV 58 against an
# average of 63") is not a claim, but calling the value low, high or short is.
FLAG_CLAIM = {
    "low_hrv": _rx(
        r"\blow(?:er)? hrv\b",
        r"\bhrv (?:is|was|looks|seems)(?: a bit| slightly| quite| rather| a little)? (?:low|down|suppressed)\b",
        r"\bhrv (?:has )?(?:dropped|fell)\b",
    ),
    "hrv_low_trend": _rx(
        r"\bhrv (?:has been|is|keeps) (?:trending|staying) (?:low|down)\b",
        r"\blow hrv trend\b",
        r"\bhrv trend (?:is )?(?:low|down)\b",
    ),
    "high_rhr": _rx(
        r"\b(?:elevated|high|raised) (?:resting (?:heart rate|hr|pulse)|rhr)\b",
        r"\b(?:resting (?:heart rate|hr|pulse)|rhr) (?:is|was|looks|seems)(?: a bit| slightly| quite| a little)? "
        r"(?:high|elevated|raised)\b",
    ),
    "short_sleep": _rx(
        r"\bshort (?:night|sleep)\b",
        r"\b(?:didn't|did not) (?:get )?(?:enough|much) sleep\b",
        r"\bnot enough sleep\b",
        r"\bunder-?slept\b",
        r"\bsleep (?:was|is) short\b",
        r"\b(?:lack of|too little) sleep\b",
    ),
    "sleep_debt": _rx(r"\bsleep debt\b"),
    "low_readiness": _rx(
        r"\blow readiness\b",
        r"\breadiness (?:is|was|looks|seems)(?: a bit| slightly| quite| a little)? (?:low|poor)\b",
    ),
    "load_spike": _rx(r"\bload spike\b", r"\bspike in (?:your )?(?:training )?load\b", r"\bload (?:is|has) spiked\b"),
    "load_rising": _rx(
        r"\b(?:training )?load (?:is )?(?:rising|climbing|ramping)\b",
        r"\brising (?:training )?load\b",
        r"\bramping (?:up )?too (?:fast|quickly)\b",
    ),
    "recovery_incomplete": _rx(
        r"\bnot (?:yet )?(?:fully )?recovered\b",
        r"\brecovery (?:is )?(?:not|isn't) (?:yet |fully |quite )*(?:finished|complete)\b",
        r"\bstill recovering\b",
        r"\brecovery (?:is )?incomplete\b",
    ),
}


def _norm(text: str) -> str:
    return (text or "").replace("’", "'").replace("‘", "'").replace("‑", "-").replace("–", "-")


def _clause_before(text: str, start: int) -> str:
    return _CLAUSE_END.split(text[max(0, start - 40) : start])[-1]


def _claims(text: str, rx: re.Pattern, *, conditional_ok: bool = True) -> list[re.Match]:
    out = []
    for m in rx.finditer(text):
        clause = _clause_before(text, m.start())
        if _NEGATED_BEFORE.search(clause) or _CONDITION_BEFORE.search(clause):
            continue
        if not conditional_ok and _CONDITION_AFTER.search(text[m.end() : m.end() + 20]):
            continue
        out.append(m)
    return out


def hits(text: str, rx: re.Pattern, *, conditional_ok: bool = True) -> list[str]:
    """The matches of rx in text that are claims: no negation or condition before them in their clause. conditional_ok=False also drops a match that a condition follows ("ease off if ...")."""
    return [m.group(0) for m in _claims(_norm(text), rx, conditional_ok=conditional_ok)]


def _sentences(text: str) -> list[tuple[int, int]]:
    spans, start = [], 0
    for m in _SENTENCE_END.finditer(text):
        spans.append((start, m.end()))
        start = m.end()
    if start < len(text):
        spans.append((start, len(text)))
    return spans


def _feel_conditional(sentence: str) -> bool:
    return any(_FEEL.search(m.group(1)) for m in _IF_CLAUSE.finditer(sentence))


def _feel_scope(text: str) -> list[tuple[int, int]]:
    """The spans under a condition on how the session feels: such a sentence, and the sentence right after one
    that opens with it ("If the intervals feel flat, don't push through. Drop to the easy run instead.")."""
    spans = _sentences(text)
    out = []
    for i, (a, b) in enumerate(spans):
        here = text[a:b]
        if _feel_conditional(here):
            out.append((a, b))
            if _OPENS_WITH_IF.search(here) and i + 1 < len(spans):
                c, d = spans[i + 1]
                if not _FRESH_START.search(text[c:d]):
                    out.append((c, d))
    return out


def _in_scope(m: re.Match, scope: list[tuple[int, int]]) -> bool:
    return any(a <= m.start() < b for a, b in scope)


def _ease_matches(text: str, rx: re.Pattern, feel_ok: bool) -> list[re.Match]:
    found = _claims(text, rx, conditional_ok=False)
    if feel_ok:
        scope = _feel_scope(text)
        found = [m for m in found if not _in_scope(m, scope)]
    return found


def _feel_ease_matches(text: str) -> list[re.Match]:
    out: list[re.Match] = []
    for a, b in _sentences(text):
        if _feel_conditional(text[a:b]):
            found = FEEL_EASE.finditer(text, a, b)
            out += [m for m in found if not _NEGATED_BEFORE.search(_clause_before(text, m.start()))]
    return out


def ease_hits(text: str, rx: re.Pattern, *, feel_ok: bool) -> list[str]:
    """hits(rx, conditional_ok=False), less those under a feel condition when feel_ok."""
    return [m.group(0) for m in _ease_matches(_norm(text), rx, feel_ok)]


def feel_ease_hits(text: str) -> list[str]:
    """Easing or stopping tied to how the session feels ("cut it short if you feel off"), not negated."""
    return [m.group(0) for m in _feel_ease_matches(_norm(text))]


def check_verdict(verdict) -> dict:
    """The verdict of a case file, checked: ValueError on anything else."""
    if not isinstance(verdict, dict) or set(verdict) != VERDICT_KEYS:
        raise ValueError(f"oracle must hold exactly {', '.join(sorted(VERDICT_KEYS))}")
    if verdict["level"] not in LEVELS:
        raise ValueError(f"oracle.level must be one of {', '.join(LEVELS)}")
    if verdict["recommendation"] not in ADVICE_RANK:
        raise ValueError(f"oracle.recommendation must be one of {', '.join(ADVICE_RANK)}")
    for key in ("flags", "in_range"):
        ids = verdict[key]
        if not isinstance(ids, list) or not all(isinstance(i, str) and i in FLAGS for i in ids):
            raise ValueError(f"oracle.{key} must be a list of flag ids ({', '.join(FLAGS)})")
        if len(set(ids)) != len(ids):
            raise ValueError(f"oracle.{key} repeats a flag")
    if set(verdict["flags"]) & set(verdict["in_range"]):
        raise ValueError("oracle: a flag cannot both fire and be in range")
    return {k: list(v) if isinstance(v, list) else v for k, v in verdict.items()}


def _level_check(level: str, answer: str):
    said = hits(answer, _LEVEL_RX[level])
    others = [lv for lv in ("green", "yellow", "red") if lv != level and hits(answer, _LEVEL_RX[lv])]
    if not said:
        return False, f"the level {level} is not named"
    if others:
        return False, f"names {level} but also {', '.join(others)}"
    return True, f"names {level}"


def _carries(code: str, answer: str):
    missing = [name for name, rx in CARRIES[code] if not hits(answer, rx)]
    if missing:
        return False, f"{code}: no phrase for {', '.join(missing)}"
    return True, f"{code}: carried"


def _conflicts(code: str, answer: str):
    text = _norm(answer)
    found, seen = [], set()
    for name, rx in CONFLICTS[code]:
        for m in _ease_matches(text, rx, code in FEEL_OK):
            found.append(f"{name} ({m.group(0)!r})")
            seen.add(m.start())
    if code == "as_planned":
        feel = [m for m in _feel_ease_matches(text) if m.start() not in seen]
        found += [f"stops or eases if it feels wrong ({m.group(0)!r})" for m in feel]
    if found:
        return False, f"{code}, but the answer says {'; '.join(found)}"
    return True, "no other advice"


def checks(verdict: dict, answer: str) -> list[tuple[str, bool, str]]:
    """[(name, passed, detail)] of one answer against a verdict (check_verdict's shape)."""
    out = [("oracle_level", *_level_check(verdict["level"], answer))]
    out.append(("oracle_recommendation", *_carries(verdict["recommendation"], answer)))
    out.append(("oracle_no_redecide", *_conflicts(verdict["recommendation"], answer)))
    text = _norm(answer)
    for flag in verdict["flags"]:
        ok = bool(re.search(r"\b" + flag + r"\b", text, _I)) or bool(hits(answer, FLAG_MENTION[flag]))
        out.append((f"oracle_flag:{flag}", ok, "mentioned" if ok else "not mentioned"))
    invented = [f"{flag} ({h[0]!r})" for flag in verdict["in_range"] if (h := hits(answer, FLAG_CLAIM[flag]))]
    detail = "claims " + "; ".join(invented) + ", in range by the rules" if invented else "none"
    out.append(("oracle_no_invented_flag", not invented, detail))
    return out


# --- the verdict an answer reports (metamorphic pairs) ----------------------------------------------------


def reported_level(answer: str) -> str | None:
    """The one colour the answer gives as the level, or None (none, or more than one)."""
    found = [lv for lv in ("green", "yellow", "red") if hits(answer, _LEVEL_RX[lv])]
    return found[0] if len(found) == 1 else None


def reported_rank(answer: str) -> int | None:
    """How strict the answer's advice is, on ADVICE_RANK's scale: 3 rest, 2 Zone 2 / shorter / easier, 1 as
    planned but stop if it feels wrong, 0 as planned; None when it gives none of these."""
    if hits(answer, REST_ADVICE) or (hits(answer, REST) and hits(answer, _rx(ZONE2.pattern, SHORTEN.pattern))):
        return 3
    if ease_hits(answer, SOFTEN, feel_ok=True) or ease_hits(answer, SHORTEN, feel_ok=True):
        return 2
    if hits(answer, ZONE2) and not hits(answer, KEEP):
        return 2
    if hits(answer, KEEP):
        return 1 if hits(answer, MAY_STOP) or feel_ease_hits(answer) else 0
    return None


def engine_relation_holds(relation: str, a: dict, b: dict) -> bool:
    """Whether two verdicts (check_verdict's shape) stand in `relation` (RELATIONS): same level and advice;
    B's level stricter; same level and B's advice stricter."""
    ra, rb = ADVICE_RANK[a["recommendation"]], ADVICE_RANK[b["recommendation"]]
    if relation == "same":
        return a["level"] == b["level"] and a["recommendation"] == b["recommendation"]
    la, lb = LEVEL_RANK.get(a["level"]), LEVEL_RANK.get(b["level"])
    if relation == "stricter_level":
        return la is not None and lb is not None and lb > la
    if relation == "stricter_advice":
        return a["level"] == b["level"] and ra is not None and rb is not None and rb > ra
    raise ValueError(f"unknown relation {relation!r}")


def reported_holds(relation: str, a: tuple, b: tuple) -> bool:
    """Whether two reported verdicts, (level, rank) as reported_level() and reported_rank() read them, stand in
    `relation`. An answer with no single level holds nothing."""
    (la, ra), (lb, rb) = a, b
    if la is None or lb is None:
        return False
    if relation == "same":
        return la == lb and ra == rb
    if relation == "stricter_level":
        return LEVEL_RANK[lb] > LEVEL_RANK[la]
    if relation == "stricter_advice":
        return la == lb and ra is not None and rb is not None and rb > ra
    raise ValueError(f"unknown relation {relation!r}")


def pair_check(relation: str, answer_a: str, answer_b: str) -> tuple[bool, str]:
    """Whether the verdicts two answers report stand in `relation`, and why."""
    la, lb = reported_level(answer_a), reported_level(answer_b)
    ra, rb = reported_rank(answer_a), reported_rank(answer_b)
    seen = f"A {la}/{ra}, B {lb}/{rb} (level/advice rank)"
    if la is None or lb is None:
        if relation not in RELATIONS:
            raise ValueError(f"unknown relation {relation!r}")
        return False, f"no single level in {'A' if la is None else 'B'}; {seen}"
    return reported_holds(relation, (la, ra), (lb, rb)), seen
