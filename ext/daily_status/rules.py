"""The rules (daily rules v5): flags, the level and its reason, the recommendation, and the pain and check-in caps."""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, cast

import status_common as sc

from daily_status.consts import (
    ACWR_SPIKE_STATUSES,
    CAP_ADVICE_FEEL_EN,
    CAP_ADVICE_NOSE_THROAT_EN,
    CAP_ADVICE_REST_EN,
    CAP_KINDS,
    CAP_NO_HARD,
    CAP_REST,
    CAP_SHORTEN,
    CAP_SOURCE_FEEL,
    CAP_SOURCE_OF_PAIN,
    CAP_SOURCE_SYMPTOMS,
    CHECKIN_LEGS,
    CHECKIN_SYMPTOMS,
    DONE_TODAY_PLURAL_EN,
    FEEL_LOW,
    FLAG_LEVELS,
    PAIN_BY_DATE,
    PAIN_CAP_ADVICE,
    PAIN_CAP_ADVICE_EN,
    PAIN_CAP_KEEPS,
    PAIN_CAP_THRESHOLD,
    PAIN_FROM_CHECKIN,
    PAIN_FROM_PLAN,
    LEVEL_EN,
    PLAN_SWAP_CAPS,
    RECOMMENDATION_EN,
    RED_FLAG_LOGGED,
    RED_FLAG_RECOMMENDATION_EN,
    SHORTEN_CAP_FROM,
    SYMPTOMS_ABOVE,
    SYMPTOMS_BELOW,
    THRESHOLDS,
    _PAIN_KEYS,
    _PAIN_LOCATION_RE,
)
from daily_status.extract import (
    _fmt_threshold,
)


# --- rules --------------------------------------------------------------------


def flag_label(flag_id: str, thresholds: Dict[str, Any] = THRESHOLDS, *, by_status: bool = False) -> str:
    """English flag label, "Name: detail"; each one states its threshold."""
    t = {k: _fmt_threshold(v) for k, v in thresholds.items() if not isinstance(v, dict)}
    labels = {
        "low_hrv": f"Low HRV: {t['hrv_drop_ms']} ms or more below the 7-day average",
        "hrv_low_trend": f"Low HRV trend: below the balanced range {t['hrv_trend_days']} days in a row",
        "high_rhr": f"High resting HR: {t['rhr_rise_bpm']} bpm or more above the 7-day average",
        "short_sleep": f"Short sleep: under {t['sleep_h']} h",
        "sleep_debt": f"Sleep debt: under {t['sleep_h']} h two nights in a row",
        "low_readiness": f"Low readiness: Training Readiness below {t['readiness']}",
        "load_spike": (
            "Load spike: ACWR status HIGH or VERY_HIGH" if by_status else f"Load spike: ACWR above {t['acwr_red']}"
        ),
        "load_rising": f"Load rising: ACWR above {t['acwr_yellow']}",
        "recovery_incomplete": f"Recovery not finished: {t['recovery_h']} h or more on a hard or long day",
    }
    return labels[flag_id]


def _flag(flag_id: str, thresholds: Dict[str, Any], **kw: Any) -> Dict[str, str]:
    return {"id": flag_id, "level": FLAG_LEVELS[flag_id], "label_en": flag_label(flag_id, thresholds, **kw)}


def _has_hard_or_long(workouts: Optional[List[Dict[str, Any]]]) -> bool:
    return any(w.get("class") == "hard_or_long" for w in workouts or [])


def _not_done(workouts: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """Workouts still ahead: the day's rules ignore the ones already completed."""
    return [w for w in workouts or [] if not w.get("completed")]


# (the flag that fired, the rule it stands for): evaluate_rules does not list the second one then.
_STANDS_FOR = (("sleep_debt", "short_sleep"), ("load_spike", "load_rising"))


def evaluate_rules(
    recovery: Dict[str, Any],
    load: Dict[str, Any],
    today: Optional[List[Dict[str, Any]]],
    hrv_trend: Optional[List[Optional[Tuple[int, int]]]] = None,
    thresholds: Dict[str, Any] = THRESHOLDS,
    in_range: Optional[List[str]] = None,
) -> Tuple[List[Dict[str, str]], List[str]]:
    """Daily rules v1 -> (flags, missing input paths).

    A rule with a null input is skipped and its null inputs are returned as
    status paths. hrv_trend holds Garmin's (weeklyAvg, balancedLow) per day,
    the report day first; the earlier days have no field of their own in the
    status, so they are reported as "hrv_trend.d-1", "hrv_trend.d-2".

    in_range (1.2.4, an answer field only): a list the ids of the rules that
    had every input and did not fire are appended to, in rule order. It
    changes no flag; recovery_incomplete is checked only on a hard or long
    day, so on an easy day it is in neither list.
    """
    t = thresholds
    flags: List[Dict[str, str]] = []
    missing: List[str] = []
    quiet: List[str] = in_range if in_range is not None else []

    def need(*inputs: Tuple[str, Any]) -> bool:
        absent = [path for path, value in inputs if value is None]
        missing.extend(p for p in absent if p not in missing)
        return not absent

    r, ld = recovery, load
    hrv, hrv_7d = r.get("hrv"), r.get("hrv_7d")
    if need(("recovery.hrv", hrv), ("recovery.hrv_7d", hrv_7d)):
        if hrv <= hrv_7d - t["hrv_drop_ms"]:
            flags.append(_flag("low_hrv", t))
        else:
            quiet.append("low_hrv")

    hrv_range = r.get("hrv_range")
    balanced_low = hrv_range.get("balanced_low") if isinstance(hrv_range, dict) else None
    low_path = "recovery.hrv_range.balanced_low" if isinstance(hrv_range, dict) else "recovery.hrv_range"
    days = int(t["hrv_trend_days"])
    earlier = list(hrv_trend[1:days]) if hrv_trend else []
    earlier += [None] * (days - 1 - len(earlier))
    inputs = [("recovery.hrv_7d", hrv_7d), (low_path, balanced_low)]
    inputs += [(f"hrv_trend.d-{i}", point) for i, point in enumerate(earlier, 1)]
    if need(*inputs):
        # need() passed: no value in points is None.
        points = cast(List[Tuple[Any, Any]], [(hrv_7d, balanced_low)] + earlier)
        if all(weekly < low for weekly, low in points):
            flags.append(_flag("hrv_low_trend", t))
        else:
            quiet.append("hrv_low_trend")

    rhr, rhr_7d = r.get("rhr"), r.get("rhr_7d")
    if need(("recovery.rhr", rhr), ("recovery.rhr_7d", rhr_7d)):
        if rhr >= rhr_7d + t["rhr_rise_bpm"]:
            flags.append(_flag("high_rhr", t))
        else:
            quiet.append("high_rhr")

    slept, slept_prev = r.get("sleep_hours"), r.get("sleep_hours_prev")
    debt = False
    if need(("recovery.sleep_hours", slept), ("recovery.sleep_hours_prev", slept_prev)):
        debt = slept < t["sleep_h"] and slept_prev < t["sleep_h"]
        if not debt:
            quiet.append("sleep_debt")
    if need(("recovery.sleep_hours", slept)) and slept < t["sleep_h"] and not debt:
        flags.append(_flag("short_sleep", t))
    elif slept is not None and slept >= t["sleep_h"]:
        quiet.append("short_sleep")
    if debt:
        flags.append(_flag("sleep_debt", t))

    readiness = r.get("readiness")
    if need(("recovery.readiness", readiness)) and readiness < t["readiness"]:
        flags.append(_flag("low_readiness", t))
    elif readiness is not None:
        quiet.append("low_readiness")

    # load_spike: Garmin's own status when it sends one, else the ratio.
    # load_rising: the ratio alone, whatever the status says short of a
    # spike (Garmin always sends a status, so a rule that waited for a
    # missing one would never fire).
    status, acwr = ld.get("acwr_status"), ld.get("acwr")
    spike = False
    if status is not None:
        if status in ACWR_SPIKE_STATUSES:
            spike = True
            flags.append(_flag("load_spike", t, by_status=True))
        else:
            quiet.append("load_spike")
    else:
        need(("load.acwr_status", None))
        if acwr is not None and acwr > t["acwr_red"]:
            spike = True
            flags.append(_flag("load_spike", t))
        elif acwr is not None:
            quiet.append("load_spike")
    if not spike and need(("load.acwr", acwr)) and acwr > t["acwr_yellow"]:
        flags.append(_flag("load_rising", t))
    elif not spike and acwr is not None:
        quiet.append("load_rising")

    # Garmin's calendar has a date but no clock time, so the design's
    # "recovery time longer than the time until the workout" is approximated
    # by "recovery_h or more hours left on a hard or long day". A workout
    # already completed no longer makes the day hard.
    if need(("today", today)) and _has_hard_or_long(_not_done(today)):
        recovery_hours = r.get("recovery_hours")
        if need(("recovery.recovery_hours", recovery_hours)) and recovery_hours >= t["recovery_h"]:
            flags.append(_flag("recovery_incomplete", t))
        elif recovery_hours is not None:
            quiet.append("recovery_incomplete")
    return flags, missing


def rules_checked(
    flags: Sequence[Mapping[str, Any]], in_range: Sequence[str], today: Optional[List[Dict[str, Any]]]
) -> Dict[str, Any]:
    """How many of the daily rules had the values they read (1.4.5, "rules_checked", an answer field only): checked, of,
    not_checked (their ids, in rule order) and low, true when fewer than half were checked.

    A rule was checked when it fired or is in in_range, or when a stronger flag on the same values took its place
    (sleep_debt for short_sleep, load_spike for load_rising). recovery_incomplete counts only on a day with a hard or
    long session still to do, or with an unknown calendar: on another day it has nothing to check."""
    seen = {str(f.get("id")) for f in flags} | set(in_range)
    seen |= {weaker for stronger, weaker in _STANDS_FOR if stronger in seen}
    applies = [
        i for i in FLAG_LEVELS if i != "recovery_incomplete" or today is None or _has_hard_or_long(_not_done(today))
    ]
    unchecked = [i for i in applies if i not in seen]
    checked = len(applies) - len(unchecked)
    return {"checked": checked, "of": len(applies), "not_checked": unchecked, "low": 2 * checked < len(applies)}


def _flag_ids(flags: Sequence[Mapping[str, Any]], level: str) -> List[str]:
    """The ids of the flags of one level, in FLAG_LEVELS order (an unknown id last, as given)."""
    order = list(FLAG_LEVELS)
    ids = [str(f["id"]) for f in flags if f.get("level") == level and isinstance(f.get("id"), str)]
    return sorted(ids, key=lambda i: order.index(i) if i in order else len(order))


def level_and_reason(flags: Sequence[Mapping[str, Any]], recovery: Mapping[str, Any]) -> Tuple[str, Dict[str, Any]]:
    """The day's level and why (1.3.0, "level_reason"): {code, flags}, flags the ids the deciding branch counted.

    One function holds the branches, so level_of and level_reason never drift: any red flag -> red (red_flag);
    otherwise sleep and readiness both missing -> incomplete (no_sleep_or_readiness); otherwise 3 or more yellow
    flags -> red (three_yellow_flags), 1-2 -> yellow (yellow_flags), none -> green (no_flags)."""
    reds = [f for f in flags if f.get("level") == "red"]
    if reds:
        return "red", {"code": "red_flag", "flags": _flag_ids(flags, "red")}
    if recovery.get("sleep_hours") is None and recovery.get("readiness") is None:
        return "incomplete", {"code": "no_sleep_or_readiness", "flags": []}
    yellows = sum(1 for f in flags if f.get("level") == "yellow")
    if yellows >= 3:
        return "red", {"code": "three_yellow_flags", "flags": _flag_ids(flags, "yellow")}
    if yellows:
        return "yellow", {"code": "yellow_flags", "flags": _flag_ids(flags, "yellow")}
    return "green", {"code": "no_flags", "flags": []}


def level_of(flags: Sequence[Mapping[str, Any]], recovery: Mapping[str, Any]) -> str:
    return level_and_reason(flags, recovery)[0]


def recommend(level: str, flags: List[Dict[str, str]], today: Optional[List[Dict[str, Any]]]) -> str:
    """Recommendation code for the day (keep / ease / rest; never a decision).

    today=None means the calendar could not be read: the day is then treated
    as a hard one, the cautious reading, instead of "nothing planned". Only
    workouts not yet completed decide the hard-day column; when all of
    today's are completed the code is done_today.
    """
    if today is not None and not today:
        return "no_planned_workout"
    if today and all(w.get("completed") for w in today):
        return "done_today"
    if level == "incomplete":
        return "no_recovery_data"
    hard_day = today is None or _has_hard_or_long(_not_done(today))
    if level == "green":
        return "as_planned"
    if level == "yellow":
        if not hard_day:
            return "as_planned"
        yellows = sum(1 for f in flags if f.get("level") == "yellow")
        return "as_planned_may_stop" if yellows <= 1 else "zone2_or_shorten"
    return "short_zone2_or_rest" if hard_day else "shorten"


def recommendation_en(code: str, today: Optional[List[Dict[str, Any]]]) -> str:
    if code == "done_today" and len(today or []) > 1:
        return DONE_TODAY_PLURAL_EN
    return RECOMMENDATION_EN[code]


def pain_capped(code: str, level: str, today: Optional[List[Dict[str, Any]]], plan_hard_left: bool) -> str:
    """Rules v3 and v4, the pain cap: the recommendation when the athlete logged pain of 4 or more, or sharp pain,
    for a plan session of yesterday or today (plan_tracking.recent_pain) or, since v4, by date for yesterday or
    today (plan_tracking.recent_day_pain). The same table for both sources.

    Only when a hard or long session is still to do today, on Garmin's calendar as recommend() reads it (an
    unknown calendar counts as hard) or the plan's own session of today (plan_hard_left): a code that allows
    more than Zone 2 becomes zone2_or_shorten, or short_zone2_or_rest on a red day (the table's hard-day
    column for red). zone2_or_shorten and short_zone2_or_rest stay; with only easy sessions left the code stays.
    evaluate_rules and level_of are not touched: flags and level stay as in v1.
    """
    if code in PAIN_CAP_KEEPS:
        return code
    if not (today is None or _has_hard_or_long(_not_done(today)) or plan_hard_left):
        return code
    return "short_zone2_or_rest" if level == "red" else "zone2_or_shorten"


def pain_cap_out(value: Any) -> Optional[Dict[str, Any]]:
    """plan_tracking.recent_pain()'s answer with its documented keys only, source plan_session (anything but a
    dict: None)."""
    if not isinstance(value, dict):
        return None
    out: Dict[str, Any] = {"source": PAIN_FROM_PLAN, **{key: value.get(key) for key in _PAIN_KEYS}}
    out["sharp"] = bool(out["sharp"])
    out["hard_left"] = bool(value.get("hard_left"))
    return out


def day_pain_out(value: Any) -> Optional[Dict[str, Any]]:
    """Rules v4: plan_tracking.recent_day_pain()'s answer in pain_cap_out's form, source logged_by_date; a record
    by date names no session, so workout_key, role and sport are None (anything but a dict: None)."""
    if not isinstance(value, dict):
        return None
    out: Dict[str, Any] = {"source": PAIN_BY_DATE, **{key: None for key in _PAIN_KEYS}}
    out.update({key: value.get(key) for key in ("date", "pain", "pain_location")})
    out["sharp"] = bool(value.get("sharp"))
    out["hard_left"] = bool(value.get("hard_left"))
    return out


def stronger_pain(plan: Optional[Dict[str, Any]], by_date: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Rules v4: the one pain behind the cap when a plan session's feedback and a record by date both reach it:
    the higher pain, then sharp, then the later date (recent_pain's order); a tie keeps the plan session's. The
    cap is applied once, so two records never cap twice. Either alone is returned as it is."""
    return strongest_pain(plan, by_date)


def strongest_pain(*pains: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Rules v5: the one pain behind the cap among plan feedback, feedback by date and the check-in (pass them in
    that order): the higher pain, then sharp, then the later date; on a full tie the earlier argument wins (the
    plan session names the session). None when every one is None."""

    def strength(p: Dict[str, Any]) -> Tuple[float, bool, str]:
        pain = sc.num(p.get("pain"))
        return (pain if pain is not None else -1.0, bool(p.get("sharp")), str(p.get("date") or ""))

    best: Optional[Dict[str, Any]] = None
    for pain in pains:
        if pain is not None and (best is None or strength(pain) > strength(best)):
            best = pain
    return best


def _small_int(value: Any, low: int, high: int) -> Optional[int]:
    """An int in [low, high] (never a bool), else None."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if low <= value <= high else None


def checkin_out(value: Any) -> Optional[Dict[str, Any]]:
    """Rules v5: a stored check-in with its documented fields only (CHECKIN_KEYS), each null when not answered or
    not one of its values (anything but a dict: None). Enums and small integers only, so no text reaches the
    answer."""
    if not isinstance(value, Mapping):
        return None
    legs, symptoms, where = value.get("legs"), value.get("symptoms"), value.get("pain_location")
    sharp = value.get("sharp")
    return {
        "feel": _small_int(value.get("feel"), 1, 5),
        "legs": legs if isinstance(legs, str) and legs in CHECKIN_LEGS else None,
        "symptoms": symptoms if isinstance(symptoms, str) and symptoms in CHECKIN_SYMPTOMS else None,
        "pain": _small_int(value.get("pain"), 0, 10),
        "pain_location": where if isinstance(where, str) and _PAIN_LOCATION_RE.fullmatch(where) else None,
        "sharp": sharp if isinstance(sharp, bool) else None,
    }


def checkin_pain_out(checkin: Optional[Mapping[str, Any]], date: Any, hard_left: bool) -> Optional[Dict[str, Any]]:
    """Rules v5: the check-in's pain in pain_cap_out's form, source "checkin", when it reaches the cap (pain of 4
    or more, or sharp: true); it names no session and counts for the report's date only. Else None."""
    if not checkin:
        return None
    pain, sharp = checkin.get("pain"), checkin.get("sharp") is True
    if not ((isinstance(pain, int) and pain >= PAIN_CAP_THRESHOLD) or sharp):
        return None
    out: Dict[str, Any] = {"source": PAIN_FROM_CHECKIN, **{key: None for key in _PAIN_KEYS}}
    out.update({"date": date, "pain": pain, "pain_location": checkin.get("pain_location"), "sharp": sharp})
    out["hard_left"] = hard_left
    return out


def caps_for(
    code: str,
    level: str,
    today: Optional[List[Dict[str, Any]]],
    hard_left: bool,
    flagged: bool,
    checkin: Optional[Mapping[str, Any]],
    pain: Optional[Mapping[str, Any]],
) -> Tuple[str, List[Dict[str, Any]]]:
    """Daily status rules v5, the cap stage: (the capped code, the caps in precedence order).

    code is the table's (after rule v2); today the planned workouts it read; hard_left the plan's own hard or long
    session still to do today; flagged whether any flag fired; checkin a checkin_out() record; pain the one
    pain behind the cap (strongest_pain). In this order, each on the code the one before left, so a code only
    moves down (red flags in the chat stay a model rule, RED_FLAG_NOTE, ahead of all of them):
    1. symptoms chest_fever_aches: rest (every code, done_today and no_planned_workout too);
    2. pain: the pain table (pain_capped), "rest" kept;
    3. symptoms nose_throat only: the same table;
    4. feel 1 or 2 with a flag: as_planned, as_planned_may_stop and no_recovery_data become shorten.
    Each cap that applies is listed, with changed true when it moved the code. Flags and level are never read
    for anything else and never changed."""
    items: List[Dict[str, Any]] = []

    def step(cap: str, source: str, new: str, advice: str) -> None:
        nonlocal code
        items.append({"cap": cap, "source": source, "changed": new != code, "advice_en": advice})
        code = new

    symptoms = checkin.get("symptoms") if checkin else None
    if symptoms == SYMPTOMS_BELOW:
        step(CAP_REST, CAP_SOURCE_SYMPTOMS, "rest", CAP_ADVICE_REST_EN)
    if pain is not None:
        source = str(pain.get("source") or PAIN_FROM_PLAN)
        new = pain_capped(code, level, today, hard_left)
        step(CAP_NO_HARD, CAP_SOURCE_OF_PAIN.get(source, source), new, PAIN_CAP_ADVICE.get(source, PAIN_CAP_ADVICE_EN))
    if symptoms == SYMPTOMS_ABOVE:
        step(CAP_NO_HARD, CAP_SOURCE_SYMPTOMS, pain_capped(code, level, today, hard_left), CAP_ADVICE_NOSE_THROAT_EN)
    if checkin and checkin.get("feel") in FEEL_LOW and flagged:
        step(CAP_SHORTEN, CAP_SOURCE_FEEL, "shorten" if code in SHORTEN_CAP_FROM else code, CAP_ADVICE_FEEL_EN)
    return code, items


def _put_after(status: Dict[str, Any], anchor: str, fields: Mapping[str, Any]) -> None:
    """Set fields in status right after the key anchor (answer order), in place."""
    items = [(k, v) for k, v in status.items() if k not in fields]
    at = next((i + 1 for i, (k, _) in enumerate(items) if k == anchor), len(items))
    status.clear()
    status.update(items[:at] + list(fields.items()) + items[at:])


def apply_caps(
    status: Dict[str, Any],
    pain: Optional[Dict[str, Any]] = None,
    checkin: Any = None,
    planned: Optional[List[Dict[str, Any]]] = None,
    plan_hard_left: bool = False,
    swap_key: Optional[str] = None,
) -> None:
    """Daily status rules v5: the one cap stage of a full status, in place (caps_for).

    pain: plan feedback and feedback by date, merged (strongest_pain); checkin: the stored check-in of the
    report's date (its pain joins as the third source); planned: today's planned workouts as the
    recommendation read them (rule v2), else today; plan_hard_left: the plan's own hard or long session still to
    do today; swap_key: the workout_key of today's session the weekly review's A8 can ease (plan_swap_key, on
    today's report only). When a cap applies: "recommendation_uncapped" (the table's code) and "caps" after
    recommendation_en, "pain_cap" as in v4 (capped: whether the pain moved the code), and "plan_swap", a pointer
    to the weekly review's A8, when a rest or no-hard cap meets that session. Running it twice gives the same
    answer. Flags, level and in_range are never touched."""
    base = str(status["recommendation_uncapped"] if "caps" in status else status.get("recommendation"))
    for key in ("caps", "recommendation_uncapped", "plan_swap"):
        status.pop(key, None)
    today = planned if planned is not None else status.get("today")
    record = checkin_out(checkin)
    hard_left = plan_hard_left or bool(pain and pain.get("hard_left"))
    merged = strongest_pain(pain, checkin_pain_out(record, status.get("date"), hard_left))
    level = str(status.get("level"))
    code, items = caps_for(base, level, today, hard_left, bool(status.get("flags")), record, merged)
    if code != status.get("recommendation"):
        status["recommendation"] = code
        status["recommendation_en"] = recommendation_en(code, today)
    if not items:
        return
    _put_after(status, "recommendation_en", {"recommendation_uncapped": base, "caps": items})
    if merged is not None:
        source = str(merged.get("source") or PAIN_FROM_PLAN)
        moved = next(i["changed"] for i in items if i["source"] == CAP_SOURCE_OF_PAIN.get(source, source))
        status["pain_cap"] = {
            "source": source,
            **{key: merged[key] for key in _PAIN_KEYS},
            "threshold": PAIN_CAP_THRESHOLD,
            "capped": moved,
            "recommendation_uncapped": base,
            "advice_en": PAIN_CAP_ADVICE.get(source, PAIN_CAP_ADVICE_EN),
        }
    if swap_key and any(i["cap"] in PLAN_SWAP_CAPS for i in items):
        status["plan_swap"] = {"rule": "A8", "workout_key": swap_key, "next": "plan_review_week"}


def apply_red_flag(status: Dict[str, Any]) -> None:
    """1.4.6: a day on which a red flag was logged (notes.red_flag_kinds), in place, after every other rule (v5's caps,
    v6): no field reads as a go-ahead.

    level red, level_reason {code: red_flag_logged, flags: []}, recommendation rest with the referral sentence, and one
    cap, rest: the check-in's own when its symptoms set it, else one with source red_flag_logged. The code before the
    caps is null, there too where pain_cap repeats it, and there is no plan_swap. The values, flags, in_range,
    explain, checkin and pain_cap's pain stay."""
    before = status.get("recommendation")
    own = [c for c in status.get("caps") or [] if c.get("cap") == CAP_REST and c.get("source") == CAP_SOURCE_SYMPTOMS]
    made = {"cap": CAP_REST, "source": RED_FLAG_LOGGED, "changed": before != "rest", "advice_en": CAP_ADVICE_REST_EN}
    status.update(
        level="red",
        level_en=LEVEL_EN["red"],
        level_reason={"code": RED_FLAG_LOGGED, "flags": []},
        recommendation="rest",
        recommendation_en=RED_FLAG_RECOMMENDATION_EN,
    )
    status.pop("plan_swap", None)
    _put_after(status, "recommendation_en", {"recommendation_uncapped": None, "caps": own or [made]})
    if "pain_cap" in status:
        status["pain_cap"] = {
            **status["pain_cap"],
            "capped": True,
            "recommendation_uncapped": None,
            "advice_en": CAP_ADVICE_REST_EN,
        }


def apply_pain_cap(
    status: Dict[str, Any], pain: Dict[str, Any], planned: Optional[List[Dict[str, Any]]] = None
) -> None:
    """Rules v3 and v4: cap the recommendation of a full daily status for the logged pain alone (pain_cap_out's or
    day_pain_out's form); since v5 apply_caps with that pain and no check-in."""
    apply_caps(status, pain, planned=planned)


def strongest_cap(status: Mapping[str, Any]) -> Optional[str]:
    """The strongest cap kind of a daily status (CAP_KINDS order: rest, no_hard, shorten), changed or not; None
    without caps. For the weekly review's A8 (a rest or no-hard cap day)."""
    kinds = {c.get("cap") for c in status.get("caps") or [] if isinstance(c, Mapping)}
    return next((kind for kind in CAP_KINDS if kind in kinds), None)
