"""The report as text (render_text)."""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Mapping, Sequence, Tuple, cast

import status_common as sc
import text_hygiene as th

from weekly_status.base import (
    ACTIVITY_LIMIT,
    CHECKIN_LEGS,
    MAX_WORDS,
    NO_DATA,
    SPORTS,
    SPORT_EN,
    THRESHOLDS,
    _CAP_EN,
    _PLAN_SPORT_EN,
    _SYMPTOMS_EN,
    _iso_day,
)


# --- text ---------------------------------------------------------------------

Segment = Tuple[str, bool]  # (text, bold)


def _signed(value: Any) -> str:
    v = sc.num(value)
    if v is None:
        return NO_DATA
    if v > 0:
        return f"+{sc.num_txt(v)}"
    if v < 0:
        return f"-{sc.num_txt(-v)}"
    return "0"


def _hm(value: Any) -> str:
    return value if isinstance(value, str) and value else NO_DATA


def _short(text: Any, limit: int = 30) -> str:
    """At most `limit` characters, ending with "…" when cut; never cut inside an emoji sequence or a mark."""
    text = str(text or "")
    return cast(str, th.cap(text, limit)) if len(text) > limit else text


def _count(count: Any, noun: str) -> str:
    """Like "1 session" or "3 sessions"."""
    count = count or 0
    return f"{sc.num_txt(count)} {noun}" + ("" if count == 1 else "s")


def _training_plan_txt(training: Any, n: Callable[[Any], str]) -> str:
    """The text's "Training plan" line from status.training_plan ("" without planned sessions): the sessions
    done, the other counts, a multisport plan's done per sport, and a fitness plan's block_ends sentence."""
    if not (isinstance(training, dict) and training.get("planned")):
        return ""
    text = f"Training plan: {n(training.get('done'))} of {n(training['planned'])} sessions done"
    extra = [
        f"{n(training[k])} {word}"
        for k, word in (
            ("partial", "partly done"),
            ("moved", "moved"),
            ("replaced", "replaced"),
            ("missed", "missed"),
            ("open", "still open"),
        )
        if training.get(k)
    ]
    text += ", " + ", ".join(extra) if extra else ""
    by_sport = training.get("by_sport")
    if isinstance(by_sport, dict) and by_sport:  # v4: a multisport plan's done per sport
        text += (
            " ("
            + ", ".join(
                f"{_PLAN_SPORT_EN.get(sport, sport)} {n(c.get('done'))} of {n(c.get('planned'))}"
                for sport, c in by_sport.items()
                if isinstance(c, dict)
            )
            + ")"
        )
    if isinstance(training.get("block_ends"), str):
        text += ". " + training["block_ends"]
    return text


def _feedback_by_date_txt(logged: Any, n: Callable[[Any], str]) -> str:
    """The text's "Logged by date" line from status.feedback_by_date ("" without a record)."""
    if not (isinstance(logged, dict) and logged.get("days")):
        return ""
    text = f"Logged by date: {_count(logged['days'], 'day')}"
    if logged.get("rpe_max") is not None:
        text += f", effort up to {n(logged['rpe_max'])} of 10"
    if logged.get("pain_days"):
        text += f", pain on {_count(logged['pain_days'], 'day')} (up to {n(logged.get('pain_max'))} of 10"
        text += (
            f", {n(logged['pain_4_or_sharp_days'])} at 4 or more or sharp)"
            if logged.get("pain_4_or_sharp_days")
            else ")"
        )
    else:
        text += ", no pain"
    return text


def _plan_lines_txt(status: Mapping[str, Any], n: Callable[[Any], str]) -> List[str]:
    """The text's "Training plan" and "Logged by date" lines, each when it has something to say."""
    texts = (
        _training_plan_txt(status.get("training_plan"), n),
        _feedback_by_date_txt(status.get("feedback_by_date"), n),
    )
    return [t for t in texts if t]


def _sleep_txt(sleep: Mapping[str, Any], t: Mapping[str, Any]) -> str:
    """The text's Sleep line."""
    if not sleep.get("nights"):
        return f"Sleep: {NO_DATA}"
    n = sc.num_txt
    text = (
        f"Sleep: average {_hm(sleep.get('avg_hhmm'))} over {_count(sleep['nights'], 'night')}"
        f" · under {n(t['sleep_h'])} h: {n(sleep.get('nights_under_6h'))}"
    )
    if sleep.get("avg_score") is not None:
        text += f" · average score {n(sleep['avg_score'])}"
    return text


def _checkin_day_txt(day: Mapping[str, Any]) -> str:
    """One check-in day: "Wed 4 Mar: feel 2, legs sore, nose and throat, pain 5 (knee, not sharp); caps it sets: no
    hard session, shorten". A field not answered says so."""
    when = _iso_day(day.get("date"))
    parts = [f"feel {sc.num_txt(day['feel'])}" if day.get("feel") is not None else "feel not answered"]
    parts.append(f"legs {day['legs']}" if day.get("legs") else "legs not answered")
    symptoms = day.get("symptoms")
    parts.append(f"symptoms {_SYMPTOMS_EN.get(str(symptoms), NO_DATA)}" if symptoms else "symptoms not answered")
    pain = day.get("pain")
    if pain is None:
        parts.append("pain not answered")
    elif pain == 0:
        parts.append("no pain")
    else:
        where = str(day.get("pain_location") or NO_DATA).replace("_", " ")
        parts.append(f"pain {sc.num_txt(pain)} ({where}, {'sharp' if day.get('sharp') else 'not sharp'})")
    text = (f"{sc.en_weekday(when, short=True)} {sc.en_date(when)}: " if when else "") + ", ".join(parts)
    caps = [_CAP_EN.get(str(c), str(c)) for c in day.get("record_caps") or []]
    return text + (f"; caps it sets: {', '.join(caps)}" if caps else "")


def _checkin_lines(block: Any, head: Callable[[str], None], item: Callable[..., None], by_day: bool) -> None:
    """The text's "Morning check-in" part from status.checkins (nothing without the block): the days checked in,
    the days per symptom group and legs answer, and with by_day one line per day."""
    if not isinstance(block, dict):
        return
    n = sc.num_txt
    head("Morning check-in")
    text = f"Checked in: {n(block.get('checked_in'))} of {_count(block.get('days'), 'day')}"
    if block.get("checked_in"):
        text += f" · days whose check-in sets a cap: {n(block.get('record_cap_days'))}"
    item(text)
    for label, counts, names in (
        ("Symptoms (days)", block.get("symptoms"), _SYMPTOMS_EN),
        ("Legs (days)", block.get("legs"), {g: g for g in CHECKIN_LEGS}),
    ):
        shown = [f"{names[k]} {n(v)}" for k, v in (counts or {}).items() if k in names and v]
        if shown:
            item(f"{label}: " + ", ".join(shown))
    if by_day:
        for day in block.get("by_day") or []:
            if isinstance(day, Mapping):
                item(_checkin_day_txt(day))


def _in_progress_lines(mark: Any) -> List[Tuple[str, List[Segment]]]:
    """The line under the level for a week that is not over (status.week_in_progress), or none."""
    if not isinstance(mark, Mapping):
        return []
    text = f"Week in progress: {sc.num_txt(mark.get('days_elapsed'))} of {_count(mark.get('days'), 'day')} are over, "
    return [("plain", [(text + "so totals and changes are not a full week's", False)])]


def _km_txt(km: Any) -> str:
    return NO_DATA if km is None else f"{sc.num_txt(km)} km"


def _volume_txt(volume: Mapping[str, Any], missing: Sequence[str]) -> List[str]:
    """The lines of the volume block. A value that could not be read (volume_gaps) costs its own number and the
    totals it belongs to, never the other sports' lines; the last line names what is not known."""
    if (volume.get("run") or {}).get("sessions") is None:  # the activities could not be read at all
        return [f"Volume: {NO_DATA}"]
    out = []
    for group in SPORTS:
        g = volume.get(group) or {}
        if not g.get("sessions") and not g.get("prev_sessions"):
            continue
        now, prev = _hm(g.get("hhmm")), _hm(g.get("prev_hhmm"))
        if group != "other":
            now, prev = f"{_km_txt(g.get('km'))} · {now}", f"{_km_txt(g.get('prev_km'))} · {prev}"
        out.append(
            f"{SPORT_EN[group].capitalize()}: {now} · {_count(g.get('sessions'), 'session')} (last week: {prev})"
        )
    if not out:
        out.append("No activities in the last two weeks")
    total = volume.get("total_hhmm")
    text = f"Total: {_hm(total)}{' h' if total else ''} (last week: {_hm(volume.get('prev_total_hhmm'))}"
    out.append(text + (f", {_signed(volume['change_pct'])}%)" if volume.get("change_pct") is not None else ")"))
    if "volume" in missing:  # a full activity page: the oldest days may be cut off
        out.append(
            f"Incomplete: Garmin's answer held {ACTIVITY_LIMIT} activities or more, so last week's "
            "numbers may be missing some"
        )
    unknown = [
        f"last week's {sport} {what[5:]}" if what.startswith("prev_") else f"{sport} {what}"
        for sport in SPORTS
        for what in ("km", "hours", "prev_km", "prev_hours")
        if f"volume.{sport}.{what}" in missing and (sport, what[-2:]) != ("other", "km")
    ]
    unknown += [
        name
        for key, name in (("total_hours", "total hours"), ("prev_total_hours", "last week's total hours"))
        if f"volume.{key}" in missing
    ]
    if unknown:
        out.append(f"Not known: {', '.join(unknown)} (Garmin sent a value that could not be read)")
    return out


def _lines(status: Dict[str, Any], compact: bool, checkin_days: bool = False) -> List[Tuple[str, List[Segment]]]:
    """(kind, segments) lines: kind "head" (bold line), "item" (bullet) or "plain". checkin_days: a line per
    check-in day (with "checkins" only)."""
    t = {**THRESHOLDS, **(status.get("thresholds") or {})}
    n = sc.num_txt
    lines: List[Tuple[str, List[Segment]]] = []

    def head(text: str) -> None:
        lines.append(("head", [(text, True)]))

    def item(*segs: Any) -> None:
        lines.append(("item", [s if isinstance(s, tuple) else (str(s), False) for s in segs]))

    start, end = _iso_day(status.get("start")), _iso_day(status.get("end"))
    span = f"{sc.en_date(start)}–{sc.en_date(end)}" if start and end else NO_DATA
    head(f"Weekly summary {span}")
    flags = status.get("flags") or []
    level_line: List[Segment] = [("Level: ", False), (status.get("level_en") or NO_DATA, True)]
    if flags:
        level_line.append((f" · flags: {len(flags)}", False))
    lines += [("plain", level_line), *_in_progress_lines(status.get("week_in_progress"))]

    head("Recovery")
    hrv = status.get("hrv") or {}
    if hrv.get("avg_7d") is None and hrv.get("avg_28d") is None:
        item(f"HRV: {NO_DATA}")
    else:
        text = f"HRV: 7-day average {n(hrv.get('avg_7d'))} (28-day average {n(hrv.get('avg_28d'))}"
        text += f", change {_signed(hrv.get('delta_ms'))})" if hrv.get("delta_ms") is not None else ")"
        if hrv.get("status_en"):
            text += f" · Garmin: {hrv['status_en']}"
        if not compact and hrv.get("balanced_low") is not None and hrv.get("balanced_upper") is not None:
            text += f" · balanced range {n(hrv['balanced_low'])}–{n(hrv['balanced_upper'])}"
        item(text)
    item(_sleep_txt(status.get("sleep") or {}, t))
    _checkin_lines(status.get("checkins"), head, item, checkin_days)

    head("Volume (vs last week)")
    volume = status.get("volume") or {}
    for text in _volume_txt(volume, status.get("missing") or []):
        item(text)

    head("Load")
    load = status.get("load") or {}
    if all(load.get(k) is None for k in ("acute", "chronic", "acwr")):
        item(f"Load: {NO_DATA}")
    else:
        text = f"Acute {n(load.get('acute'))} · chronic {n(load.get('chronic'))}"
        if load.get("chronic_7d_ago") is not None:
            text += f" (a week ago {n(load['chronic_7d_ago'])}, {_signed(load.get('chronic_change'))})"
        text += f" · ACWR {n(load.get('acwr'))}"
        if load.get("acwr_status_en"):
            text += f" ({load['acwr_status_en']})"
        item(text)
        if not compact and load.get("optimal_min") is not None and load.get("optimal_max") is not None:
            item(f"Optimal range for acute load: {n(load['optimal_min'])}–{n(load['optimal_max'])}")

    head("Plan and long session")
    plan = status.get("plan") or {}
    if plan.get("scheduled") is None:
        item(f"Plan: {NO_DATA}")
    elif plan["scheduled"] == 0:
        item("Plan: no workouts scheduled")
    elif plan.get("completed") is None:
        item(f"Plan: {n(plan['scheduled'])} scheduled · done: {NO_DATA}")
    elif (
        due := plan.get("due") if plan.get("due") is not None else plan["scheduled"] - (plan.get("upcoming") or 0)
    ) == 0:
        text = f"Plan: {n(plan['scheduled'])} scheduled, all still ahead"
        if plan.get("done_early"):
            text += f" ({n(plan['done_early'])} already done)"
        item(text)
    else:
        text = f"Plan: {n(plan['completed'])} of {n(due)} done"
        if plan.get("completion_pct") is not None:
            text += f" ({n(plan['completion_pct'])}%)"
        on_day = plan.get("on_planned_day")
        if on_day is not None and on_day != plan["completed"]:
            text += f", {n(on_day)} of them on the planned day"
        if plan.get("upcoming"):
            text += f", {n(plan['upcoming'])} still ahead"
            if plan.get("done_early"):
                text += f" ({n(plan['done_early'])} already done)"
        item(text)
    for text in _plan_lines_txt(status, n):
        item(text)
    long_session = status.get("long_session")
    if not long_session:
        if any((volume.get(group) or {}).get("hours") is None for group in ("run", "bike")):
            item(f"Long session: {NO_DATA}")
        else:
            item(f"Long session: no ride or run of {n(t['long_session_min'])} min or more")
    else:
        when = " ".join(p for p in (long_session.get("weekday_en"), long_session.get("date_en")) if p)
        text = f"Long session: {SPORT_EN.get(long_session.get('sport'), long_session.get('sport') or '')}"
        if when:
            text += f" on {when}"
        text += f" · {_hm(long_session.get('hhmm'))} h"
        if not compact and long_session.get("name"):
            text += f" ({sc.isolate(_short(long_session['name']))})"
        if long_session.get("decoupling_pct") is None:
            text += f" · HR drift: {NO_DATA}"
        else:
            text += f" · HR drift {_signed(long_session['decoupling_pct'])}%"
            if long_session.get("interpretation"):
                text += f" · {long_session['interpretation']}"
        item(text)

    head("Fitness, weight and gear")
    fitness = status.get("fitness") or {}
    text = (
        f"VO2max run {n(fitness.get('vo2max_run'))} · bike {n(fitness.get('vo2max_bike'))}"
        f" · training status: {fitness.get('training_status_en') or NO_DATA}"
    )
    if not compact:
        text += f" · load balance: {fitness.get('training_balance_en') or NO_DATA}"
    item(text)
    body = status.get("body") or {}
    if body.get("weight_kg") is None:
        item(f"Weight: {NO_DATA}")
    else:
        text = f"Weight: {n(body['weight_kg'])} kg (weighed {body.get('weighed_on_en') or NO_DATA}"
        if body.get("weight_change_kg") is not None:
            text += f", change {_signed(body['weight_change_kg'])} kg"
        item(text + ")")
    worn = [g for g in status.get("gear") or [] if g.get("pct_of_max") is not None and g["pct_of_max"] >= t["gear_pct"]]
    for g in worn[:3]:
        item(
            f"Gear: {sc.isolate(_short(g.get('name')))} {n(g.get('km'))} of {n(g.get('max_km'))} km ({n(g['pct_of_max'])}%)"
        )
    if len(worn) > 3:
        item(f"Gear: {len(worn) - 3} more")

    labels = "; ".join(f.get("label_en", "") for f in flags) if flags else "none"
    lines.append(("plain", [("Flags:", True), (f" {labels}", False)]))
    return lines


def _format(lines: List[Tuple[str, List[Segment]]]) -> str:
    """Markdown (CommonMark): a blank line before every non-bullet line, or a
    heading would merge into the paragraph or bullet above it; the bullets of
    one group stay on consecutive lines.
    """
    out: List[str] = []
    for kind, segs in lines:
        body = "".join(
            f"**{sc.md_escape(text)}**" if is_bold and text else sc.md_escape(text) for text, is_bold in segs
        )
        if kind != "item" and out:
            out.append("")
        out.append(("- " if kind == "item" else "") + body)
    return "\n".join(out)


def render_text(status: Dict[str, Any], fmt: str = "markdown") -> str:
    """Deterministic English weekly text from the status dict (<= MAX_WORDS words).

    fmt="markdown" (the only format): **bold**, "- " bullets, Markdown
    special characters escaped. Nulls print "no data". Gear lines only for
    gear at or above the limit. Over MAX_WORDS, the check-in's day lines go
    first, then the details the compact text leaves out.
    """
    if fmt != "markdown":
        raise ValueError("fmt must be 'markdown'")
    # The text ends with these notes, which count toward MAX_WORDS (key mode's last).
    notes = [status.get(name) for name in ("multisport_note", "key_mode_note")]
    end = [("plain", [(note, False)]) for note in notes if note]
    # 1.3.2: the check-in's day lines go first, so the rest of the text is as without them.
    for compact, days in ((False, True), (False, False), (True, False)):
        text = _format(_lines(status, compact, checkin_days=days) + end)
        if sc.word_count(text) <= MAX_WORDS:
            break
    return text
