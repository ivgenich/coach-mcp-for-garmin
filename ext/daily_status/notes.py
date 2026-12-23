"""The fixed notes of a full status (1.4.5): what the server says beside the rules, never one of them.

red_flag_note (or unchecked_note), then symptom_note, then race_note, red_flag_note before the level, the others right after the
recommendation and its caps. finish_status adds them
once the cap stage has made the advice, so no note reads into a level, a flag, a cap or a recommendation (since 1.4.6 the
red flag itself does: rules.apply_red_flag, beside red_flag_note), and a
note that cannot be worked out is left out, except that unchecked_note says so for red_flag_note. The texts are constants of consts.py: no note holds a pain, a symptom
or a Garmin value, only a date and a race's letter.
"""

from __future__ import annotations

import datetime as dt
from typing import Any, Collection, Dict, List, Mapping, Optional, Sequence, Tuple

from daily_status.consts import (
    PAIN_NOTE_EN,
    RACE_NOTE_DAYS,
    RACE_NOTE_EN,
    RED_FLAG_GONE,
    RED_FLAG_HELD,
    RED_FLAG_REFERRAL_EN,
    RED_FLAG_STORED,
    RED_FLAG_STORED_SYMPTOMS,
    SYMPTOM_NOTE_DAYS,
    SYMPTOM_NOTE_EN,
    SYMPTOMS_ABOVE,
    SYMPTOMS_BELOW,
    UNCHECKED_NOTE_EN,
)

# The answer's order; put_notes keeps it whatever order the notes were made in.
NOTE_KEYS = ("red_flag_note", "unchecked_note", "symptom_note", "race_note")


def red_flag_kinds(record: Optional[Mapping[str, Any]], held: Collection[str]) -> Tuple[str, ...]:
    """The kinds of red flag logged today, () for none: a mark or a stored record says so (held, the kinds of
    red_flag_days.py), or today's check-in still does (a record from before 1.4.5 has no mark)."""
    answers = record or {}
    stored = {"pain": answers.get("sharp") is True, "symptoms": answers.get("symptoms") == SYMPTOMS_BELOW}
    return tuple(kind for kind in ("pain", "symptoms") if kind in held or stored[kind])


def red_flag_told(values: Mapping[str, Any]) -> Optional[str]:
    """The doctor sentence, as an answer's note, for a red flag a log_feedback or log_checkin call itself tells (its
    values: sharp pain, or the symptoms that mean rest), or None. For a call that stored nothing (1.4.6)."""
    if values.get("sharp") in (True, "true"):
        return RED_FLAG_STORED
    return RED_FLAG_STORED_SYMPTOMS if values.get("symptoms") == SYMPTOMS_BELOW else None


def cleared_note(note: str, before: Optional[Collection[str]], after: Optional[Collection[str]]) -> str:
    """The note of a clear, with what is true of the day's red flag after it (1.4.6): `before` and `after` are the kinds
    that held (red_flag_days.holds_for; None: not read). `note` alone when none held; "nothing changed" goes when one
    did, since a clear also removes what a refused call left."""
    if after is not None and not after and not before:
        return note
    said = UNCHECKED_NOTE_EN if after is None else RED_FLAG_HELD[tuple(after)] if after else RED_FLAG_GONE
    return note.replace("; nothing changed", "") + " " + said


def referral_said(status: Mapping[str, Any]) -> bool:
    """Whether a cap's advice already has the referral sentence."""
    return any(RED_FLAG_REFERRAL_EN in str(cap.get("advice_en")) for cap in status.get("caps") or [])


def _latest_answer(earlier: Any, day: dt.date, field: str) -> Optional[Tuple[dt.date, Mapping[str, Any]]]:
    """The latest of the check-ins `earlier` (checkin.checkins_between's records) before `day` that answered `field`. A
    field left out is "not asked", never "gone"."""
    answered: List[Tuple[dt.date, Mapping[str, Any]]] = []
    for row in earlier if isinstance(earlier, list) else []:
        if not isinstance(row, Mapping) or row.get(field) is None:
            continue
        try:
            when = dt.date.fromisoformat(str(row.get("date")))
        except ValueError:
            continue
        if when < day:
            answered.append((when, row))
    return max(answered, key=lambda item: item[0]) if answered else None


def _symptoms_since(day: dt.date, earlier: Any) -> Optional[dt.date]:
    """The date of the latest check-in that answered symptoms, when it named a symptom group."""
    found = _latest_answer(earlier, day, "symptoms")
    return found[0] if found is not None and found[1]["symptoms"] in (SYMPTOMS_ABOVE, SYMPTOMS_BELOW) else None


def _sharp_pain_since(day: dt.date, earlier: Any, logged: Collection[dt.date], checkins: bool) -> Optional[dt.date]:
    """The latest date sharp pain was logged for, in a check-in (`checkins`: count them) or with log_feedback (`logged`),
    unless a later check-in answered pain without it. One of the same date does not end log_feedback's: the
    session can have come after it."""
    found = _latest_answer(earlier, day, "pain")
    dates = [when for when in logged if when < day and (found is None or when >= found[0])]
    if checkins and found is not None and found[1].get("sharp") is True:
        dates.append(found[0])
    return max(dates, default=None)


def symptom_note(
    day: dt.date,
    record: Optional[Mapping[str, Any]],
    earlier: Any,
    held: Collection[str] = (),
    logged: Collection[dt.date] = (),
    carried: bool = False,
) -> Optional[str]:
    """What asks for today's check-in, for SYMPTOM_NOTE_DAYS days after symptoms or (1.4.6) sharp pain, or None: one
    sentence for each, symptoms first. `earlier`: the check-ins of the days before (None: not known, so no note);
    `logged`: the dates of log_feedback's sharp pain (plan_tracking.sharp_pain_days). Today's check-in (`record`)
    ends the one it answers, and so does a kind that red_flag_note speaks of today (`held`): that one says to skip
    training. `carried`: rules v6 is on and carries the check-ins' caps with their own advice, so only
    log_feedback's pain is left to say."""
    if not isinstance(earlier, list):
        return None
    answers = record or {}
    said = []
    if "symptoms" not in held and answers.get("symptoms") is None and not carried:
        said.append((SYMPTOM_NOTE_EN, _symptoms_since(day, earlier)))
    if "pain" not in held and answers.get("pain") is None:
        said.append((PAIN_NOTE_EN, _sharp_pain_since(day, earlier, logged, not carried)))
    texts = [
        text.format(date=when.isoformat())
        for text, when in said
        if when is not None and (day - when).days <= SYMPTOM_NOTE_DAYS
    ]
    return " ".join(texts) or None


def race_note(races: Sequence[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    """{"race", "date", "days_to", "note_en"} when the active plan's next race is on the report's date or the day
    after it, else None. races: plan_context's (days_to counts from the report's date); of two the nearer, then A."""
    near = []
    for race in races:
        days = race.get("days_to")
        if isinstance(days, int) and not isinstance(days, bool) and 0 <= days <= RACE_NOTE_DAYS:
            near.append((days, str(race.get("race")), str(race.get("date"))))
    if not near:
        return None
    days, letter, date = min(near)
    return {"race": letter, "date": date, "days_to": days, "note_en": RACE_NOTE_EN}


def put_notes(status: Dict[str, Any], notes: Mapping[str, Any]) -> None:
    """Set the notes that are not None in `status`: red_flag_note before the level, so no softer advice comes first, the
    others after the recommendation and its caps, in NOTE_KEYS' order."""
    found = [(key, notes[key]) for key in NOTE_KEYS if notes.get(key) is not None]
    if not found:
        return
    items = [(k, v) for k, v in status.items() if k not in NOTE_KEYS]
    keys = [k for k, _ in items]
    at = max(
        (keys.index(k) + 1 for k in ("recommendation", "recommendation_en", "caps") if k in keys), default=len(keys)
    )
    items[at:at] = [item for item in found if item[0] != "red_flag_note"]
    top = keys.index("level") if "level" in keys else 0
    items[top:top] = [item for item in found if item[0] == "red_flag_note"]
    status.clear()
    status.update(items)


def note_text(status: Mapping[str, Any], key: str) -> Optional[str]:
    """A note's sentence for the report text."""
    note = status.get(key)
    text = note.get("note_en") if isinstance(note, Mapping) else note
    return text if isinstance(text, str) and text else None
