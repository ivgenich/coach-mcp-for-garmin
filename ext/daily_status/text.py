"""The report as text (render_text)."""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Mapping, Optional, Tuple

import status_common as sc
import text_hygiene as th

from daily_status.consts import (
    CAP_KINDS,
    CAP_NO_HARD,
    CAP_REST,
    CAP_SHORTEN,
    CAP_SOURCE_FEEL,
    CAP_SOURCE_SYMPTOMS,
    LEVEL_EN,
    MAX_WORDS,
    NO_VALUE,
    PAIN_BY_DATE,
    PAIN_FROM_CHECKIN,
    RECOMMENDATION_EN,
    RED_FLAG_REFERRAL_EN,
    SYMPTOMS_ABOVE,
    SYMPTOMS_BELOW,
    SYMPTOMS_NONE,
    TEXT_FORMATS,
    _ACWR_STATUS_EN,
    _OTHER_TYPE_EN,
    _READINESS_LEVEL_EN,
    _SPORT_EN,
)
from daily_status.extract import (
    _READINESS_CONTEXT_EN,
    _text,
)
from daily_status.notes import (
    NOTE_KEYS,
    note_text,
    referral_said,
)


# --- text ---------------------------------------------------------------------


class _Fmt:
    """Markdown escaping, bold and bullets for the report text."""

    def esc(self, text: Any) -> str:
        return sc.md_escape("" if text is None else str(text))

    def bold(self, text: Any) -> str:
        return f"**{self.esc(text)}**"

    def join(self, title: str, lines: List[str]) -> str:
        return "\n".join([title, ""] + [f"- {line}" for line in lines])


def _title_date(status: Dict[str, Any]) -> str:
    raw = status.get("date") or ""
    try:
        day = dt.date.fromisoformat(str(raw))
    except ValueError:
        return str(raw)
    return f"{sc.en_weekday(day, short=True)} {sc.en_date(day)}"


_NAME_MAX_CHARS = 40


def _short_name(name: Any, max_words: int) -> Optional[str]:
    """Workout name on one line: at most max_words words and ~40 characters."""
    text = _text(name)
    if not text or max_words <= 0:
        return None
    words = text.split()
    kept: List[str] = []
    for word in words[:max_words]:
        if kept and len(" ".join(kept + [word])) > _NAME_MAX_CHARS:
            break
        # Never ends inside an emoji sequence or a combining mark: no lone joiner, no half family or flag.
        kept.append(th.cut(word, _NAME_MAX_CHARS))
    short = " ".join(kept)
    return short if len(kept) == len(words) and short == " ".join(words) else short + "…"


def _sport_txt(item: Dict[str, Any]) -> str:
    sport = item.get("sport") or "other"
    if sport == "other":
        return _OTHER_TYPE_EN.get(str(item.get("type") or "").lower(), _SPORT_EN["other"])
    return _SPORT_EN.get(sport, _SPORT_EN["other"])


def _class_txt(w: Dict[str, Any]) -> str:
    hard, long_ = bool(w.get("hard")), bool(w.get("long"))
    if hard and long_:
        return "hard and long"
    if hard:
        return "hard"
    return "long" if long_ else "easy"


def _workout_txt(w: Dict[str, Any], name_words: int) -> str:
    parts = [_sport_txt(w)]
    if w.get("minutes") is not None:
        parts.append(f"{sc.num_txt(w['minutes'])} min")
    if w.get("km"):
        parts.append(f"{sc.num_txt(w['km'])} km")
    parts.append(_class_txt(w))
    if w.get("completed"):
        parts.append("done")
    name = sc.isolate(_short_name(w.get("name"), name_words))
    return f"{name} ({', '.join(parts)})" if name else ", ".join(parts)


def _session_txt(s: Dict[str, Any], detail: bool) -> str:
    text = _sport_txt(s)
    if s.get("minutes") is not None:
        text += f" {sc.num_txt(s['minutes'])} min"
    if detail and s.get("km"):
        text += f" {sc.num_txt(s['km'])} km"
    if detail and s.get("load") is not None:
        text += f", load {sc.num_txt(s['load'])}"
    return text


def _done_txt(s: Dict[str, Any], detail: bool) -> str:
    """One finished activity of today: start time, then like a session of yesterday."""
    text = _session_txt(s, detail)
    return f"{s['start_local']} {text}" if s.get("start_local") else text


def _metric_vs_avg(label: str, value: Any, avg: Any) -> str:
    if value is None and avg is None:
        return f"{label}: {NO_VALUE}"
    return f"{label}: {sc.num_txt(value)} (7-day avg: {sc.num_txt(avg)})"


def _workouts_txt(workouts: List[Dict[str, Any]], name_words: int, max_items: int) -> str:
    shown = "; ".join(_workout_txt(w, name_words) for w in workouts[:max_items])
    extra = len(workouts) - max_items
    return shown + (f"; {extra} more" if extra > 0 else "")


_LINK_STATUS_EN = {
    "done": "done",
    "done_early": "done a day early",
    "done_late": "done a day late",
    "partial": "partly done",
    "partial_early": "partly done a day early",
    "partial_late": "partly done a day late",
    "replaced": "replaced by another sport",
    "missed": "missed",
}


def _plan_session_txt(plan: Dict[str, Any]) -> str:
    """One plan session: role and sport, planned distance (a swim's in metres) and minutes, its link status."""
    role = str(plan.get("role") or "session")
    parts = [role.replace("_", " ")]
    if role != "brick_ride":  # "brick ride", not "brick ride bike"
        parts.append(_sport_txt(plan))
    if plan.get("planned_km"):
        if plan.get("sport") == "swim":
            parts.append(f"{sc.num_txt(round(float(plan['planned_km']) * 1000))} m")
        else:
            parts.append(f"{sc.num_txt(plan['planned_km'])} km")
    if plan.get("planned_min"):
        parts.append(f"{sc.num_txt(plan['planned_min'])} min")
    text = " ".join(parts)
    link = _LINK_STATUS_EN.get(str(plan.get("link_status") or ""))
    if link:
        text += f" ({link})"
    return text


def _plan_txt(plan: Dict[str, Any]) -> str:
    """The "Plan" line: today's plan session, how it went and whether feedback is due."""
    if plan.get("role") == "rest" and not plan.get("workout_key"):
        return (
            "Plan: rest day"
            + ("; feedback due (effort and pain)" if plan.get("feedback_due") else "")
            + _block_ends_txt(plan)
        )
    plans = plan.get("plans")
    sessions = [p for p in plans if isinstance(p, dict)] if isinstance(plans, list) and len(plans) > 1 else [plan]
    text = "Plan: " + "; ".join(_plan_session_txt(p) for p in sessions)
    if plan.get("feedback_due"):
        text += "; feedback due (effort and pain)"
    return text + _block_ends_txt(plan)


def _block_ends_txt(plan: Mapping[str, Any]) -> str:
    """The plan line's last clause for a fitness plan whose block ends soon (plan.block_ends)."""
    hint = plan.get("block_ends")
    return f". {hint}" if isinstance(hint, str) and hint else ""


def _pain_txt(pain: Dict[str, Any], short: bool = False, bare: bool = False) -> str:
    """The "Pain" line: the logged pain behind the pain cap, its session (by its planned date: a session done a
    day early or late counts on the day it was done too), and the advice in short. short (compact text): the
    pain and the advice only, so the line fits MAX_WORDS on a red day with many flags. bare: the pain only, on a day with
    red_flag_note (1.4.6), whose sentence stands alone."""
    parts = [f"Pain {sc.num_txt(pain.get('pain'))}"]
    if pain.get("pain_location") and pain.get("pain_location") != "none":
        parts.append(str(pain["pain_location"]).replace("_", " "))
    if pain.get("sharp"):
        parts.append("sharp")
    if bare:
        return ", ".join(parts)
    if short:
        return f"{', '.join(parts)}: no hard session today; see a physiotherapist or doctor if it persists"
    if pain.get("source") == PAIN_FROM_CHECKIN:  # rules v5: the morning check-in's pain
        return (
            f"{', '.join(parts)}, in the check-in: no hard session today; "
            "if it persists or is sharp, see a physiotherapist or doctor"
        )
    if pain.get("source") == PAIN_BY_DATE:  # rules v4: no session to name
        return (
            f"{', '.join(parts)}, logged for {pain.get('date')}: no hard session today; "
            "if it persists or is sharp, see a physiotherapist or doctor"
        )
    role = str(pain.get("role") or "session").replace("_", " ")
    sport = "" if role == "brick ride" else " " + _sport_txt(pain)
    return (
        f"{', '.join(parts)} after the {role}{sport} planned for {pain.get('date')}: no hard session today; "
        "if it persists or is sharp, see a physiotherapist or doctor"
    )


_SYMPTOMS_EN = {
    SYMPTOMS_NONE: "no cold symptoms",
    SYMPTOMS_ABOVE: "nose and throat",
    SYMPTOMS_BELOW: "chest, fever or aches",
}
_CAP_EN = {CAP_REST: "rest today", CAP_NO_HARD: "easy only today", CAP_SHORTEN: "shorten the session"}


def _checkin_txt(status: Mapping[str, Any]) -> Optional[str]:
    """The "Check-in" line (rules v5): the fields answered, then the strongest cap the check-in's symptoms or feel
    set ("Check-in: feel 2, legs heavy, nose and throat; easy only today"). Its pain shows here only when the
    "Pain" line does not show it. None without a stored check-in."""
    record = status.get("checkin")
    if not isinstance(record, Mapping):
        return None
    parts = []
    if record.get("feel") is not None:
        parts.append(f"feel {record['feel']}")
    if record.get("legs"):
        parts.append(f"legs {record['legs']}")
    if record.get("symptoms") in _SYMPTOMS_EN:
        parts.append(_SYMPTOMS_EN[record["symptoms"]])
    pain_cap = status.get("pain_cap")
    pain_shown = isinstance(pain_cap, Mapping) and pain_cap.get("source") == PAIN_FROM_CHECKIN
    if record.get("pain") is not None and not pain_shown:
        parts.append("no pain" if record["pain"] == 0 else f"pain {record['pain']}")
    text = "Check-in: " + (", ".join(parts) if parts else "nothing answered")
    kinds = {
        c.get("cap")
        for c in status.get("caps") or []
        if isinstance(c, Mapping) and c.get("source") in (CAP_SOURCE_SYMPTOMS, CAP_SOURCE_FEEL)
    }
    strongest = next((kind for kind in CAP_KINDS if kind in kinds), None)
    return text + (f"; {_CAP_EN[strongest]}" if strongest else "")


def _cap_referral(status: Mapping[str, Any]) -> bool:
    """Whether the text needs the referral sentence of a rest cap's advice: no red_flag_note gives it."""
    return note_text(status, "red_flag_note") is None and referral_said(status)


def _daily_lines(status: Dict[str, Any], f: _Fmt, compact: int) -> Tuple[str, List[Tuple[str, str]]]:
    """Title and (key, line) pairs; compact 0..2 shortens names and lists."""
    rec = status.get("recovery") or {}
    load = status.get("load") or {}
    name_words = (6, 3, 0)[compact]
    max_items = (10, 3, 2)[compact]
    title = f.bold(f"Daily status, {_title_date(status)}")
    lines = [("level", f"Level: {f.bold(status.get('level_en') or LEVEL_EN.get(status.get('level'), NO_VALUE))}")]
    checked = status.get("rules_checked")
    if isinstance(checked, Mapping) and checked.get("low"):
        few = (
            f"Data: only {sc.num_txt(checked.get('checked'))} of {sc.num_txt(checked.get('of'))} rules had their values"
        )
        lines.append(("coverage", f.esc(few)))

    sleep = f"Sleep: {rec.get('sleep_hhmm') or NO_VALUE}"
    if rec.get("sleep_hhmm"):
        sleep += f" (score {sc.num_txt(rec.get('sleep_score'))})"
    lines.append(("sleep", f.esc(sleep)))
    lines.append(("hrv", f.esc(_metric_vs_avg("HRV", rec.get("hrv"), rec.get("hrv_7d")))))
    lines.append(("rhr", f.esc(_metric_vs_avg("Resting HR", rec.get("rhr"), rec.get("rhr_7d")))))

    # Says which reading the score is (wake-up, or the fallback after a workout); the recovery clock is newer.
    where = _READINESS_CONTEXT_EN.get(rec.get("readiness_context") or "") if rec.get("readiness") is not None else None
    ready = f"Readiness{' ' + where if where else ''}: {sc.num_txt(rec.get('readiness'))}"
    level_word = _READINESS_LEVEL_EN.get(rec.get("readiness_level") or "")
    if rec.get("readiness") is not None and level_word:
        ready += f" ({level_word})"
    hours = rec.get("recovery_hours")
    ready += f", recovery: {sc.num_txt(hours)}" + (" h" if hours is not None else "")
    lines.append(("readiness", f.esc(ready)))

    acwr_status = load.get("acwr_status")
    acwr = f"Load: ACWR {sc.num_txt(load.get('acwr'))}"
    acwr += f" ({_ACWR_STATUS_EN.get(acwr_status, acwr_status)})" if acwr_status else f" (status: {NO_VALUE})"
    lines.append(("load", f.esc(acwr)))

    yesterday = load.get("yesterday")
    if yesterday is None:
        lines.append(("yesterday", f.esc(f"Yesterday: {NO_VALUE}")))
    elif not yesterday:
        lines.append(("yesterday", f.esc("Yesterday: no workouts logged")))
    elif compact >= 2:
        count = len(yesterday)
        lines.append(("yesterday", f.esc(f"Yesterday: {count} workout{'' if count == 1 else 's'}")))
    else:
        lines.append(("yesterday", f.esc("Yesterday: " + "; ".join(_session_txt(s, compact == 0) for s in yesterday))))

    today = status.get("today")
    if today is None:
        lines.append(("today", f.esc(f"Today: {NO_VALUE}")))
    elif today:
        lines.append(("today", f.esc("Today: " + _workouts_txt(today, name_words, max_items))))
    plan = status.get("plan")
    if isinstance(plan, dict):
        lines.append(("plan", f.esc(_plan_txt(plan))))
    done = status.get("today_done")
    if done:
        if compact >= 2:
            count = len(done)
            lines.append(("done", f.esc(f"Done today: {count} activit{'y' if count == 1 else 'ies'}")))
        else:
            shown = "; ".join(_done_txt(s, compact == 0) for s in done[:max_items])
            extra = len(done) - max_items
            lines.append(("done", f.esc("Done today: " + shown + (f"; {extra} more" if extra > 0 else ""))))
    rec_text = status.get("recommendation_en") or RECOMMENDATION_EN.get(status.get("recommendation"), NO_VALUE)
    if not note_text(status, "red_flag_note"):  # on a red-flag day the doctor sentence stands alone (1.4.5)
        lines.append(("recommendation", f"Recommendation: {f.bold(rec_text)}"))
    for key in NOTE_KEYS:  # fixed sentences (1.4.5): whole, never dropped, and not counted in MAX_WORDS
        sentence = note_text(status, key)
        if sentence and key == "red_flag_note":  # before everything else
            lines.insert(0, (key, f.esc(sentence)))
        elif sentence:
            lines.append((key, f.esc(sentence)))
    if _cap_referral(status):  # a rest cap says it in the answer only: the text shows no cap's advice
        lines.insert(0, ("red_flag_note", f.esc(RED_FLAG_REFERRAL_EN)))
    checkin = _checkin_txt(status)
    if checkin:
        lines.append(("checkin", f.esc(checkin)))
    for cap in status.get("caps") or []:  # rules v6 (RULES_V6=on): never dropped, as the check-in's own line
        if isinstance(cap, Mapping) and cap.get("from"):
            carried = f"Carried over from the check-in of {cap['from']}: {_CAP_EN.get(str(cap.get('cap')), NO_VALUE)}"
            lines.append(("carried", f.esc(carried)))
    pain = status.get("pain_cap")
    if isinstance(pain, dict):
        lines.append(("pain", f.esc(_pain_txt(pain, compact >= 1, note_text(status, "red_flag_note") is not None))))

    # The "tomorrow" line only when tomorrow holds a hard or long workout.
    hard_tomorrow = [w for w in status.get("tomorrow") or [] if w.get("class") == "hard_or_long"]
    if hard_tomorrow:
        lines.append(("tomorrow", f.esc("Tomorrow: " + _workouts_txt(hard_tomorrow, name_words, max_items))))

    labels = [fl.get("label_en") for fl in status.get("flags") or [] if fl.get("label_en")]
    lines.append(("flags", f.esc("Flags: " + ("; ".join(labels) if labels else "none"))))
    return title, lines


def _probe_lines(status: Dict[str, Any], f: _Fmt) -> Tuple[str, List[str]]:
    title = f.bold(_title_date(status))
    if status.get("sleep_synced"):
        end = status.get("sleep_end_local")
        sleep = "Sleep: synced" + (f", ended at {end}" if end else "")
    else:
        sleep = "Sleep: not synced from the watch yet"
    if status.get("readiness_ready") is None and status.get("key_mode_note"):
        ready = "Readiness: " + sc.NOT_WITH_KEY
    else:
        ready = "Readiness: " + ("has a score" if status.get("readiness_ready") else "no score yet")
    return title, [f.esc(sleep), f.esc(ready)]


def render_text(status: Dict[str, Any], fmt: str = "markdown") -> str:
    """Deterministic English text of a daily status (or probe) dict.

    fmt "markdown" (the only format): **bold**, "- " bullets, Markdown
    special characters escaped. At most MAX_WORDS words: names, yesterday's
    details and long workout lists are shortened when the full text would be
    longer. The fixed notes (NOTE_KEYS) and a rest cap's referral sentence come whole on top of that.
    """
    if fmt not in TEXT_FORMATS:
        raise ValueError(f"fmt must be 'markdown', got {fmt!r}")
    f = _Fmt()
    # Key mode: the text ends with the note, and the note counts toward MAX_WORDS.
    note = status.get("key_mode_note")
    end = "\n\n" + f.esc(note) if note else ""
    limit = MAX_WORDS + sum(sc.word_count(note_text(status, key) or "") for key in NOTE_KEYS)
    limit += sc.word_count(RED_FLAG_REFERRAL_EN) if _cap_referral(status) else 0
    if status.get("kind") == "daily_probe":
        return f.join(*_probe_lines(status, f)) + end
    for compact in (0, 1, 2):
        title, pairs = _daily_lines(status, f, compact)
        text = f.join(title, [line for _, line in pairs]) + end
        if sc.word_count(text) <= limit:
            return text
    # Rare with Garmin data (compact 2 has no names, at most two workouts per
    # line and the short pain line; a red day with most flags, a two-session
    # plan day and a pain cap gets here); kept so the limit holds whatever the
    # input. The pain, check-in and recommendation lines are never dropped (a
    # day with red_flag_note has no recommendation line to begin with).
    for key in ("yesterday", "done", "tomorrow", "today", "plan"):
        pairs = [(k, line) for k, line in pairs if k != key]
        text = f.join(title, [line for _, line in pairs]) + end
        if sc.word_count(text) <= limit:
            break
    return text
