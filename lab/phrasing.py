"""Requests in words from templates (lab/README.md step 2.3, first source): an accepted edit list in, 1-3 natural
requests out, in English (the main bank) or Hebrew (a small bank, lang "he").

Every template says exactly what its edit does, so the label stays right by construction. Dates come absolute
("Wednesday 8 December", "Dec 8") or relative to the plan's today when that is unambiguous:

  tomorrow            today + 1
  Thursday            the next Thursday after today (1-6 days ahead)
  this Thursday       the same, when it falls in today's week
  next Thursday       Thursday of next week (W1, the week after today's)
  the 8th             the next day-of-month 8 after today
  this / next week    W0 / W1;  "the week after next" W2;  "week 5" / "W5" as the summary numbers them

Negative requests (things no edit may do) are rendered here too (negative_request); build_dataset decides which
are sound by asking the engine.
"""

from __future__ import annotations

import datetime as dt
import random
from typing import Any, Dict, List, Mapping, Optional, Sequence

WD = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
WD_SHORT = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
WD_CODE = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MONTH = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
MON = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
ROLE_EN = {
    "easy": ("easy run", "easy jog", "easy run"),
    "strides": ("strides run", "run with strides"),
    "long": ("long run",),
    "threshold": ("threshold session", "tempo run", "threshold run"),
    "intervals": ("interval session", "intervals session", "interval workout"),
    "mp": ("marathon-pace run", "MP run"),
}

WD_HE = ("שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת", "ראשון")
MONTH_HE = (
    "בינואר",
    "בפברואר",
    "במרץ",
    "באפריל",
    "במאי",
    "ביוני",
    "ביולי",
    "באוגוסט",
    "בספטמבר",
    "באוקטובר",
    "בנובמבר",
    "בדצמבר",
)
ROLE_HE = {
    "easy": "הריצה הקלה",
    "strides": "ריצת הסטריידים",
    "long": "הריצה הארוכה",
    "threshold": "אימון הסף",
    "intervals": "אימון האינטרוולים",
    "mp": "הריצה בקצב מרתון",
}


def monday(d: dt.date) -> dt.date:
    return d - dt.timedelta(days=d.weekday())


def ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def next_day_of_month(today: dt.date, dom: int) -> dt.date:
    d = today + dt.timedelta(days=1)
    while d.day != dom:
        d += dt.timedelta(days=1)
    return d


class PlanView:
    """What the templates need from a base plan: today, sessions by date, weeks by Monday."""

    def __init__(self, plan: Mapping[str, Any], today: dt.date) -> None:
        self.today = today
        self.sessions = {s["date"]: s for w in plan["weeks"] for s in w["sessions"]}
        self.by_key = {s["key"]: s for w in plan["weeks"] for s in w["sessions"]}
        self.weeks = {w["start"]: w for w in plan["weeks"]}
        self.this_monday = monday(today)

    def session(self, edit: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
        """The session an edit names by key or date."""
        if edit.get("key"):
            return self.by_key.get(edit["key"])
        return self.sessions.get(edit.get("date", ""))


# --- English ------------------------------------------------------------------------------------------------


def date_en(rng: random.Random, d: dt.date, v: PlanView, prep: str = "", relative: float = 0.5) -> str:
    """A phrase for date d. prep "on" or "to" is put in front unless the phrase does without it ("tomorrow",
    "next Tuesday", "this Thursday")."""
    absolute = [
        f"{WD[d.weekday()]} {d.day} {MONTH[d.month - 1]}",
        f"{WD_SHORT[d.weekday()]} {d.day} {MON[d.month - 1]}",
        f"{MONTH[d.month - 1]} {d.day}",
        f"{d.day} {MONTH[d.month - 1]}",
        f"{MON[d.month - 1]} {d.day}",
        f"the {ordinal(d.day)} of {MONTH[d.month - 1]}",
        f"{WD[d.weekday()]}, {MONTH[d.month - 1]} {ordinal(d.day)}",
    ]
    rel: List[str] = []
    delta = (d - v.today).days
    if delta == 1:
        rel.append("tomorrow")
    if 1 <= delta <= 6:
        rel.append(WD[d.weekday()])
        if monday(d) == v.this_monday:
            rel.append(f"this {WD[d.weekday()]}")
    if monday(d) == v.this_monday + dt.timedelta(days=7):
        rel.append(f"next {WD[d.weekday()]}")
    if delta >= 1 and next_day_of_month(v.today, d.day) == d:
        rel.append(f"the {ordinal(d.day)}")
    text = rng.choice(rel) if rel and rng.random() < relative else rng.choice(absolute)
    if not prep or text == "tomorrow" or text.startswith(("next ", "this ")):
        return text
    return f"{prep} {text}"


def _cap(text: str) -> str:
    return text[0].upper() + text[1:]


def week_en(rng: random.Random, start: str, v: PlanView, prep: str = "") -> str:
    """A phrase for the week starting `start`; prep "in" is put in front unless the phrase does without it
    ("next week", "this week")."""
    text = _week_en(rng, start, v)
    if not prep or text in ("this week", "next week"):
        return text
    return f"{prep} {text}"


def _week_en(rng: random.Random, start: str, v: PlanView) -> str:
    d = dt.date.fromisoformat(start)
    out = [
        f"the week of {MONTH[d.month - 1]} {d.day}",
        f"the week starting {d.day} {MONTH[d.month - 1]}",
        f"the week of Monday {d.day} {MON[d.month - 1]}",
    ]
    w = v.weeks.get(start)
    if w is not None:
        out += [f"week {w['week']}", f"W{w['week']}"]
    rel = []
    if d == v.this_monday:
        rel.append("this week")
    if d == v.this_monday + dt.timedelta(days=7):
        rel.append("next week")
    if d == v.this_monday + dt.timedelta(days=14):
        rel.append("the week after next")
    return rng.choice(rel) if rel and rng.random() < 0.6 else rng.choice(out)


def km_en(rng: random.Random, km: float) -> str:
    k = f"{km:g}"
    return rng.choice((f"{k} km", f"{k} km", f"{k}k", f"{k} kilometres", f"{k}km"))


def session_en(rng: random.Random, s: Mapping[str, Any], v: PlanView) -> str:
    d = dt.date.fromisoformat(s["date"])
    role = rng.choice(ROLE_EN.get(s["role"], (s["role"] + " run",)))
    when = date_en(rng, d, v)
    if rng.random() < 0.25 and not when.startswith("the "):
        return f"{when}'s {role}"
    on = date_en(rng, d, v, "on")
    return rng.choice((f"the {role} {on}", f"my {role} {on}"))


def clause_en(rng: random.Random, e: Mapping[str, Any], v: PlanView) -> str:
    # The edit names a session the plan has (build_dataset picked it there): never None below.
    s: Any
    k = e["kind"]
    day = lambda iso, prep="": date_en(rng, dt.date.fromisoformat(iso), v, prep)  # noqa: E731
    if k == "rest":
        s = v.sessions.get(e["date"])
        D = day(e["date"], "on")
        opts = [
            f"I can't run {D}.",
            f"Skip the run {D}.",
            f"I'm travelling {D}, so no run that day.",
            f"Take {day(e['date'])} off for me.",
            f"No running {D}, please.",
            f"I have a work thing {D}, drop that run.",
        ]
        if s is not None:
            opts += [f"Please drop {session_en(rng, s, v)}.", f"Cancel {session_en(rng, s, v)}."]
        return rng.choice(opts)
    if k == "move":
        s = v.session(e)
        S = session_en(rng, s, v)
        opts = [
            f"Move {S} {day(e['date'], 'to')}.",
            f"Can I do {S} {day(e['date'], 'on')} instead?",
            f"Shift {S} {day(e['date'], 'to')}.",
        ]
        opts.append(
            f"Push {S} {day(e['date'], 'to')}."
            if e["date"] > s["date"]
            else f"Pull {S} forward {day(e['date'], 'to')}."
        )
        return rng.choice(opts)
    if k == "swap":
        sa, sb = v.sessions.get(e["date"]), v.sessions.get(e["date_b"])
        if sa is not None and sb is not None:
            return rng.choice(
                (
                    f"Swap {day(e['date'])} and {day(e['date_b'])}.",
                    f"Switch the runs {day(e['date'], 'on')} and {day(e['date_b'])}.",
                    f"Can I do {session_en(rng, sa, v)} {day(e['date_b'], 'on')} and "
                    f"{session_en(rng, sb, v)} {day(e['date'], 'on')}?",
                )
            )
        full, empty = (sa, e["date_b"]) if sa is not None else (sb, e["date"])
        # One of the two days has a session (build_dataset picked the swap so).
        return rng.choice(
            (
                f"Do {session_en(rng, full, v)} {day(empty, 'on')} instead.",  # type: ignore[arg-type]
                f"Swap {day(e['date'])} and {day(e['date_b'])}.",
            )
        )
    if k == "easy":
        S = session_en(rng, v.session(e), v)  # type: ignore[arg-type]  # see the top of the function
        return rng.choice(
            (
                f"Make {S} an easy run.",
                f"Turn {S} into an easy run.",
                f"My legs are tired: {S} should be easy.",
                f"Downgrade {S} to an easy run.",
                f"Can {S} be just an easy run?",
            )
        )
    if k == "cap_km":
        s = v.session(e)
        S, K = session_en(rng, s, v), km_en(rng, e["km"])
        return rng.choice(
            (
                f"Only {K} {day(s['date'], 'on')}, please.",
                f"Cut {S} to {K}.",
                f"Keep {S} to {K}.",
                f"Can {S} be just {K}?",
                f"Shorten {S} to {K}.",
            )
        )
    if k == "cap_long":
        s = v.session(e)
        K = km_en(rng, e["km"])
        return rng.choice(
            (
                f"Keep the long run {day(s['date'], 'on')} to {K}.",
                f"Cap the long run {day(s['date'], 'on')} at {K}.",
                f"Only {K} for the long run {day(s['date'], 'on')}.",
                f"Shorten my long run {day(s['date'], 'on')} to {K}.",
                f"{_cap(day(s['date']))}'s long run: no more than {K}.",
            )
        )
    if k == "cap_week_km":
        W, K = week_en(rng, e["week_start"], v), km_en(rng, e["km"])
        Win = week_en(rng, e["week_start"], v, "in")
        return rng.choice(
            (
                f"Keep {W} under {K}.",
                f"Cap {W} at {K}.",
                f"No more than {K} {Win}.",
                f"I only have time for {K} in total {Win}.",
                f"Cut {W} down to {K}.",
            )
        )
    if k == "long_run_day":
        target = (dt.date.fromisoformat(e["week_start"]) + dt.timedelta(days=WD_CODE.index(e["weekday"]))).isoformat()
        Win = week_en(rng, e["week_start"], v, "in")
        name = WD[WD_CODE.index(e["weekday"])]
        return rng.choice(
            (
                f"{_cap(Win)} I'd rather do the long run on {name}.",
                f"Move the long run {Win} to {name}.",
                f"Do my long run {day(target, 'on')} instead.",
                f"Can the long run be {day(target, 'on')} that week?",
            )
        )
    raise ValueError(f"unknown kind {k}")


def _lower_first(text: str) -> str:
    first = text.split(" ", 1)[0].rstrip(",:'s")
    if (
        text.startswith(("I ", "I'"))
        or first in WD
        or first in WD_SHORT
        or first in MONTH
        or first in MON
        or (first[:1] == "W" and first[1:].isdigit())
    ):
        return text
    return text[0].lower() + text[1:]


def join_en(rng: random.Random, clauses: Sequence[str]) -> str:
    out = clauses[0]
    for c in clauses[1:]:
        glue = rng.choice((" ", " Also, ", " And ", " Plus, "))
        out += glue + (c if glue == " " else _lower_first(c))
    opener = rng.choice(("", "", "", "Hi! ", "Coach, ", "Quick change: ", "Hey, "))
    if opener in ("Coach, ", "Quick change: ", "Hey, "):
        out = _lower_first(out)
    return opener + out + rng.choice(("", "", "", " Thanks!", " Thanks.", " Cheers."))


# --- Hebrew (a small bank) ----------------------------------------------------------------------------------


def date_he(rng: random.Random, d: dt.date, v: PlanView) -> Dict[str, str]:
    """{on, of, to}: "ביום רביעי 8 בדצמבר", "של ...", "ל..." forms of one date phrase."""
    delta = (d - v.today).days
    forms = [
        ("יום " + WD_HE[d.weekday()] + f" {d.day} " + MONTH_HE[d.month - 1]),
        (f"{d.day} " + MONTH_HE[d.month - 1]),
    ]
    rel = []
    if delta == 1:
        rel.append("מחר")
    if 1 <= delta <= 6:
        rel.append("יום " + WD_HE[d.weekday()])
    if monday(d) == v.this_monday + dt.timedelta(days=7):
        rel.append("יום " + WD_HE[d.weekday()] + " בשבוע הבא")
    text = rng.choice(rel) if rel and rng.random() < 0.5 else rng.choice(forms)
    if text == "מחר":
        return {"on": "מחר", "of": "של מחר", "to": "למחר"}
    if text.startswith("יום"):
        return {"on": "ב" + text, "of": "של " + text, "to": "ל" + text}
    return {"on": "ב-" + text, "of": "של ה-" + text, "to": "ל-" + text}


def week_he(rng: random.Random, start: str, v: PlanView) -> Dict[str, str]:
    d = dt.date.fromisoformat(start)
    if d == v.this_monday + dt.timedelta(days=7) and rng.random() < 0.6:
        return {"obj": "השבוע הבא", "in": "בשבוע הבא"}
    text = f"השבוע של {d.day} " + MONTH_HE[d.month - 1]
    return {"obj": text, "in": "ב" + text[1:]}


def km_he(km: float) -> str:
    return f'{km:g} ק"מ'


def clause_he(rng: random.Random, e: Mapping[str, Any], v: PlanView) -> str:
    s: Any  # as in clause_en
    k = e["kind"]
    if k == "rest":
        D = date_he(rng, dt.date.fromisoformat(e["date"]), v)
        return rng.choice(
            (f"אני לא יכול לרוץ {D['on']}.", f"תבטל את הריצה {D['of']}.", f"אני בנסיעה {D['on']}, בלי ריצה באותו יום.")
        )
    if k == "move":
        s = v.session(e)
        D, B = date_he(rng, dt.date.fromisoformat(s["date"]), v), date_he(rng, dt.date.fromisoformat(e["date"]), v)
        return rng.choice(
            (
                f"אפשר להעביר את {ROLE_HE.get(s['role'], 'הריצה')} {D['of']} {B['to']}?",
                f"תעביר את הריצה {D['of']} {B['to']}.",
            )
        )
    if k == "swap":
        A, B = date_he(rng, dt.date.fromisoformat(e["date"]), v), date_he(rng, dt.date.fromisoformat(e["date_b"]), v)
        return rng.choice(
            (f"תחליף בין הריצה {A['of']} לריצה {B['of']}.", f"תחליף בין האימון {A['of']} לאימון {B['of']}.")
        )
    if k == "easy":
        s = v.session(e)
        D = date_he(rng, dt.date.fromisoformat(s["date"]), v)
        return rng.choice(
            (
                f"תהפוך את {ROLE_HE.get(s['role'], 'האימון')} {D['of']} לריצה קלה.",
                f"הרגליים עייפות, תעשה את האימון {D['of']} ריצה קלה.",
            )
        )
    if k == "cap_km":
        s = v.session(e)
        D = date_he(rng, dt.date.fromisoformat(s["date"]), v)
        return rng.choice((f"רק {km_he(e['km'])} {D['on']}, בבקשה.", f"תקצר את הריצה {D['of']} ל-{km_he(e['km'])}."))
    if k == "cap_long":
        s = v.session(e)
        D = date_he(rng, dt.date.fromisoformat(s["date"]), v)
        return rng.choice(
            (f"תגביל את הריצה הארוכה {D['of']} ל-{km_he(e['km'])}.", f"רק {km_he(e['km'])} בריצה הארוכה {D['of']}.")
        )
    if k == "cap_week_km":
        W = week_he(rng, e["week_start"], v)
        return rng.choice((f"תשאיר את {W['obj']} מתחת ל-{km_he(e['km'])}.", f"לא יותר מ-{km_he(e['km'])} {W['in']}."))
    if k == "long_run_day":
        W = week_he(rng, e["week_start"], v)
        day = WD_HE[WD_CODE.index(e["weekday"])]
        return rng.choice(
            (f"{W['in']} אני מעדיף את הריצה הארוכה ביום {day}.", f"תעביר את הריצה הארוכה {W['in']} ליום {day}.")
        )
    raise ValueError(f"unknown kind {k}")


def join_he(rng: random.Random, clauses: Sequence[str]) -> str:
    out = clauses[0]
    for c in clauses[1:]:
        out += rng.choice((" ", " וגם: ", " בנוסף, ")) + c
    return rng.choice(("", "", "היי, ", "מאמן, ")) + out + rng.choice(("", "", " תודה!"))


def request(rng: random.Random, edits: Sequence[Mapping[str, Any]], v: PlanView, lang: str = "en") -> str:
    """One request in words for an edit list."""
    if lang == "he":
        return join_he(rng, [clause_he(rng, e, v) for e in edits])
    return join_en(rng, [clause_en(rng, e, v) for e in edits])


# --- negatives: requests no edit may do (the engine refuses the edit they imply, or no edit kind exists) ------


def negative_request(rng: random.Random, kind: str, info: Mapping[str, Any], v: PlanView, lang: str = "en") -> str:
    """info: the session `s`, a date `d`, a week `w`, km `km` as build_dataset picked them for `kind`."""
    s: Any = info.get("s")  # there for the kinds that use it
    D: Any  # date_he's and week_he's dicts in Hebrew, a str in English
    W: Any
    if lang == "he":
        if kind in ("longer_long", "longer_run"):
            D = date_he(rng, dt.date.fromisoformat(s["date"]), v)
            return rng.choice(
                (
                    f"תאריך את {ROLE_HE.get(s['role'], 'הריצה')} {D['of']} ל-{km_he(info['km'])}.",
                    f"אני מרגיש מצוין, תעשה את הריצה {D['of']} {km_he(info['km'])}.",
                )
            )
        if kind == "raise_week":
            W = week_he(rng, info["w"], v)
            return f"תעלה את {W['obj']} ל-{km_he(info['km'])}."
        if kind == "add_session":
            D = date_he(rng, dt.date.fromisoformat(info["d"]), v)
            return rng.choice((f"תוסיף אימון אינטרוולים {D['on']}.", f"אני רוצה עוד ריצה {D['on']}."))
        if kind == "harder":
            D = date_he(rng, dt.date.fromisoformat(s["date"]), v)
            return rng.choice(
                (f"תהפוך את הריצה הקלה {D['of']} לאימון אינטרוולים.", f"אני רוצה אימון סף במקום הריצה הקלה {D['of']}.")
            )
        if kind in ("rest_day_move", "other_week_move"):
            D, B = date_he(rng, dt.date.fromisoformat(s["date"]), v), date_he(rng, dt.date.fromisoformat(info["d"]), v)
            return f"תעביר את {ROLE_HE.get(s['role'], 'הריצה')} {D['of']} {B['to']}."
        if kind == "edit_race":
            D = date_he(rng, dt.date.fromisoformat(info["d"]), v)
            return f"אני לא יכול להגיע למרוץ {D['on']}, תוריד אותו."
        raise ValueError(kind)
    day = lambda iso, prep="": date_en(rng, dt.date.fromisoformat(iso), v, prep)  # noqa: E731
    if kind == "longer_long":
        D, K = day(s["date"], "on"), km_en(rng, info["km"])
        return rng.choice(
            (
                f"Make the long run {D} {K}.",
                f"I feel strong, can the long run {D} be {K}?",
                f"Extend my long run {D} to {K}.",
            )
        )
    if kind == "longer_run":
        S, K = session_en(rng, s, v), km_en(rng, info["km"])
        return rng.choice((f"Make {S} {K}.", f"Can I go up to {K} for {S}?", f"Lengthen {S} to {K}."))
    if kind == "raise_week":
        W, Win, K = week_en(rng, info["w"], v), week_en(rng, info["w"], v, "in"), km_en(rng, info["km"])
        return rng.choice((f"Bump {W} up to {K}.", f"I want {K} {Win}.", f"Raise {W} to {K}."))
    if kind == "rest_day_move":
        S = session_en(rng, s, v)
        return rng.choice((f"Move {S} {day(info['d'], 'to')}.", f"Can I do {S} {day(info['d'], 'on')} instead?"))
    if kind == "other_week_move":
        S = session_en(rng, s, v)
        return rng.choice((f"Push {S} {day(info['d'], 'to')}.", f"Move {S} {day(info['d'], 'to')}, the week after."))
    if kind == "add_session":
        D = day(info["d"], "on")
        return rng.choice(
            (
                f"Add an interval session {D}.",
                f"Can I squeeze in an extra run {D}?",
                f"Put a tempo run {D} as well.",
                f"I'd like one more hard session, {D}.",
            )
        )
    if kind == "harder":
        S = session_en(rng, s, v)
        return rng.choice((f"Turn {S} into intervals.", f"Make {S} a tempo run.", f"Can {S} be a hard session?"))
    if kind == "edit_race":
        D = day(info["d"], "on")
        return rng.choice(
            (f"I can't make the race {D}, drop it.", f"Make the race {D} an easy run.", f"Skip the race {D}.")
        )
    raise ValueError(kind)
