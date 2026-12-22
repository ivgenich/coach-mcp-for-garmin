"""The fixed notes of a full status (1.4.5): what the server says beside the rules, never one of them.

red_flag_note, then symptom_note, then race_note, right after the recommendation and its caps. finish_status adds them
once the cap stage has made the advice, so no note reads into a level, a flag, a cap or a recommendation, and a
note that cannot be worked out is left out. The texts are constants of consts.py: no note holds a pain, a symptom
or a Garmin value, only a date and a race's letter.
"""

from __future__ import annotations

from typing import Any, Dict, Mapping, Optional, Sequence

from daily_status.consts import (
    RACE_NOTE_DAYS,
    RACE_NOTE_EN,
)

# The answer's order; put_notes keeps it whatever order the notes were made in.
NOTE_KEYS = ("red_flag_note", "symptom_note", "race_note")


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
    """Set the notes that are not None in `status`, after the recommendation and its caps, in NOTE_KEYS' order."""
    found = [(key, notes[key]) for key in NOTE_KEYS if notes.get(key) is not None]
    if not found:
        return
    items = [(k, v) for k, v in status.items() if k not in NOTE_KEYS]
    keys = [k for k, _ in items]
    at = max(
        (keys.index(k) + 1 for k in ("recommendation", "recommendation_en", "caps") if k in keys), default=len(keys)
    )
    status.clear()
    status.update(items[:at] + found + items[at:])


def note_text(status: Mapping[str, Any], key: str) -> Optional[str]:
    """A note's sentence for the report text."""
    note = status.get(key)
    text = note.get("note_en") if isinstance(note, Mapping) else note
    return text if isinstance(text, str) and text else None
