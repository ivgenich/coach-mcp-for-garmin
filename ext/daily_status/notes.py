"""The fixed notes of a full status (1.4.5): what the server says beside the rules, never one of them.

red_flag_note (or unchecked_note), then symptom_note, then race_note, red_flag_note before the level, the others right after the
recommendation and its caps. finish_status adds them
once the cap stage has made the advice, so no note reads into a level, a flag, a cap or a recommendation, and a
note that cannot be worked out is left out, except that unchecked_note says so for red_flag_note. The texts are constants of consts.py: no note holds a pain, a symptom
or a Garmin value, only a date and a race's letter.
"""

from __future__ import annotations

import datetime as dt
from typing import Any, Collection, Dict, List, Mapping, Optional, Sequence, Tuple

from daily_status.consts import (
    RACE_NOTE_DAYS,
    RACE_NOTE_EN,
    RED_FLAG_DAY_EN,
    RED_FLAG_REFERRAL_EN,
    SYMPTOM_NOTE_DAYS,
    SYMPTOM_NOTE_EN,
    SYMPTOMS_ABOVE,
    SYMPTOMS_BELOW,
)

# The answer's order; put_notes keeps it whatever order the notes were made in.
NOTE_KEYS = ("red_flag_note", "unchecked_note", "symptom_note", "race_note")


def red_flag_note(
    status: Mapping[str, Any],
    record: Optional[Mapping[str, Any]],
    held: Collection[str],
) -> Optional[str]:
    """The referral sentence for today's report when sharp pain or symptoms that mean rest were logged today: a mark
    or a stored record says so (held, the kinds of red_flag_days.py), or, for the pain, today's check-in still does
    (a record from before 1.4.5 has no mark; symptoms still stored are the rest cap). None when a rest
    cap already gives the sentence (referral_said): it is said once."""
    checked = record is not None and record.get("sharp") is True
    kinds = tuple(k for k in ("pain", "symptoms") if k in held or (k == "pain" and checked))
    return None if not kinds or referral_said(status) else RED_FLAG_DAY_EN[kinds]


def referral_said(status: Mapping[str, Any]) -> bool:
    """Whether a cap's advice already has the referral sentence."""
    return any(RED_FLAG_REFERRAL_EN in str(cap.get("advice_en")) for cap in status.get("caps") or [])


def symptom_note(
    day: dt.date, record: Optional[Mapping[str, Any]], earlier: Any, held: Collection[str] = ()
) -> Optional[str]:
    """The sentence that asks for today's check-in when the latest earlier one that answered symptoms (`earlier`:
    checkin.checkins_between's records) named a symptom group and is at most SYMPTOM_NOTE_DAYS days old, and today's
    (`record`) has not answered them. A field left out is "not asked", never "gone". None while red_flag_note holds
    for symptoms (`held`): it says to skip training, and this sentence that today's advice does not count them."""
    if "symptoms" in held:
        return None
    if record is not None and record.get("symptoms") is not None:
        return None
    answered: List[Tuple[dt.date, Any]] = []
    for row in earlier if isinstance(earlier, list) else []:
        if not isinstance(row, Mapping) or row.get("symptoms") is None:
            continue
        try:
            when = dt.date.fromisoformat(str(row.get("date")))
        except ValueError:
            continue
        if when < day:
            answered.append((when, row["symptoms"]))
    if not answered:
        return None
    when, symptoms = max(answered, key=lambda item: item[0])
    if symptoms not in (SYMPTOMS_ABOVE, SYMPTOMS_BELOW) or (day - when).days > SYMPTOM_NOTE_DAYS:
        return None
    return SYMPTOM_NOTE_EN.format(date=when.isoformat())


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
