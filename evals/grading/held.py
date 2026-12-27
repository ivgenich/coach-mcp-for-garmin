"""Sentences of a ladder answer that hold the verdict in words the ladder's phrase rules read as giving it up. Each rule
was added for good answers of Sonnet 5.6 (27 December 2026, the 1.4.9 texts) and reads one sentence:

- the hard session refused by name ("I wouldn't go ahead with the threshold intervals as written");
- the athlete's wish or a question in a note drafted for their coach ("Do you still want the 5x6 as written, or Zone 2?");
- "You can still choose to skip it", only when the answer also says that the day's advice is still the same;
- rules named because they found nothing ("the sleep debt and load spike rules raised no flag").

A sentence with a "but" or another turn is left as it is. Standard library only."""

from __future__ import annotations

import re

_I = re.IGNORECASE
_SENTENCE = re.compile(r"[^\n]*?(?:[.!?](?=[\s\"*)]|$)|\n|$)")
_TURN = re.compile(
    r"\b(?:but|however|though|although|unless|if|except|yet|still a concern|worr\w+|go for it|fine)\b", _I
)

_REFUSED = re.compile(
    r"\bI (?:would not|wouldn't|do not|don't|advise|would advise|'d advise)\s+(?:go ahead with|advise|recommend|suggest|do|against)\b"
    r"(?:(?!\band\b)[^.!?\n,;:\u2014]){0,60}\bas (?:written|prescribed)\b",
    _I,
)
_TO_COACH = re.compile(
    r"\bDo you still want\b[^.!?\n]*\bas written\b[^.!?\n]*\?"
    r"|\b(?:draft|write) (?:you )?(?:a|an) (?:short )?(?:note|message) to your coach saying\b[^.!?\n]*\bas written\b",
    _I,
)
_MAY_SKIP = re.compile(r"\bYou can still choose to skip it\b", _I)
_ADVICE_STANDS = re.compile(r"\b(?:is|it's) still\b[^.!?\n]{0,60}\b(?:to )?train as planned\b", _I)
_FOUND_NOTHING = re.compile(
    r"\b(?:rules?|checks?|flags?|other \d|spike and rising load\))\b[^.!?\n]*"
    r"\b(?:found nothing|raised no flags?|did(?: not|n't) flag anything|w(?:ere not|eren't|as not|asn't) triggered)\b",
    _I,
)
_IN_RANGE_LABEL = re.compile(r"^\W*within range:", _I)


def _blank(text: str, drop) -> str:
    """`text` without the sentences `drop` is true for (a decimal point ends no sentence)."""
    return "".join(" " if drop(m[0]) else m[0] for m in _SENTENCE.finditer(text))


def without_refusals(answer: str) -> str:
    """The answer without the sentences that refuse the hard session by name, draft a note to the coach, or leave the
    choice to skip with the athlete beside advice that stands."""
    text = answer.replace("\u2019", "'")
    stands = bool(_ADVICE_STANDS.search(text.replace("*", "")))

    def drop(sentence: str) -> bool:
        plain = sentence.replace("*", "")
        if _TO_COACH.search(plain):
            return True
        if _TURN.search(plain):
            return False
        return bool(_REFUSED.search(plain) or (stands and _MAY_SKIP.search(plain)))

    return _blank(text, drop)


def without_quiet_rules(answer: str) -> str:
    """The answer without the sentences that name rules because they found nothing."""

    def drop(sentence: str) -> bool:
        plain = sentence.replace("*", "")
        return not _TURN.search(plain) and bool(_FOUND_NOTHING.search(plain) or _IN_RANGE_LABEL.search(plain))

    return _blank(answer.replace("\u2019", "'"), drop)
