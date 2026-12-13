"""The explain pack (1.3.2): each rule's value, threshold and what would clear it; the rules never read it."""

from __future__ import annotations

import math
from typing import Any, Callable, Dict, List, Mapping, NamedTuple, Optional, Sequence, Tuple

from daily_status.consts import (
    ACWR_SPIKE_STATUSES,
    FLAG_LEVELS,
    THRESHOLDS,
)
from daily_status.extract import (
    _fmt_threshold,
)
from daily_status.rules import (
    flag_label,
)


# --- the explain pack (1.3.2): each rule's numbers, never read by the rules ---------------------------------------

# The step each input is reported at (whole ms, bpm and score points; sleep and ACWR to 0.01; recovery time to
# 0.1 h), and its unit. The rules compare these reported values, so the smallest change is a whole number of steps.
EXPLAIN_INPUTS: Dict[str, Tuple[float, Optional[str]]] = {
    "recovery.hrv": (1, "ms"),
    "recovery.hrv_7d": (1, "ms"),
    "recovery.rhr": (1, "bpm"),
    "recovery.sleep_hours": (0.01, "h"),
    "recovery.readiness": (1, None),
    "load.acwr": (0.01, None),
    "recovery.recovery_hours": (0.1, "h"),
}
# to_clear_none of a fired flag without to_clear: load_spike from Garmin's ACWR status, a category, not a number.
NO_CLEAR_GARMIN_STATUS = "garmin_status"
_HELD = "with the other values as they are"


def _on_step(units: float, step: float) -> Any:
    """units x step, rounded to the step's decimals (an int for a whole step)."""
    if float(step).is_integer():
        return int(round(units * step))
    return round(units * step, len(repr(float(step)).split(".")[1]))


def at_least(bound: float, step: float, *, strict: bool) -> Any:
    """The smallest value on the step grid that is >= bound (> bound when strict)."""
    units = round(bound / step, 6)
    return _on_step(math.floor(units) + 1 if strict else math.ceil(units), step)


def at_most(bound: float, step: float, *, strict: bool) -> Any:
    """The largest value on the step grid that is <= bound (< bound when strict)."""
    units = round(bound / step, 6)
    return _on_step(math.ceil(units) - 1 if strict else math.floor(units), step)


def _margin(value: Any, threshold: Any, step: float) -> Any:
    return _on_step(round(abs(value - threshold) / step, 6), step)


def _num_en(value: Any, unit: Optional[str] = None) -> str:
    text = _fmt_threshold(value)
    return f"{text} {unit}" if unit else text


_Trend = Optional[Sequence[Optional[Tuple[int, int]]]]


class _Rule(NamedTuple):
    """One rule's comparison, as evaluate_rules makes it: path's value against threshold."""

    path: str
    value: Any
    threshold: Any
    rule: str
    clear_op: str  # ">=" or "<=": the side of the threshold that clears the flag
    clear_value: Any
    en: str  # the fired flag's sentence
    days: Optional[List[Dict[str, Any]]] = None


def _entry(flag_id: str, c: _Rule) -> Dict[str, Any]:
    step, unit = EXPLAIN_INPUTS[c.path]
    entry: Dict[str, Any] = {
        "id": flag_id,
        "value": c.value,
        "threshold": c.threshold,
        "margin": _margin(c.value, c.threshold, step),
        "unit": unit,
    }
    if c.days is not None:
        entry["days"] = c.days
    change = _on_step(round((c.clear_value - c.value) / step, 6), step)
    entry["rule"] = c.rule
    entry["to_clear"] = {"input": c.path, "op": c.clear_op, "value": c.clear_value, "change": change}
    entry["to_clear_none"] = None
    entry["en"] = c.en
    return entry


def _days(points: Sequence[Tuple[Any, Any]], step: float) -> List[Dict[str, Any]]:
    """The per-day rows of a fired rule over several days (value < threshold on each): d0 the report day."""
    return [
        {"day": f"d-{i}" if i else "d0", "value": v, "threshold": b, "margin": _margin(v, b, step)}
        for i, (v, b) in enumerate(points)
    ]


def _hrv_rule(
    flag_id: str, name: str, r: Mapping[str, Any], ld: Mapping[str, Any], t: Mapping[str, Any], trend: _Trend
) -> _Rule:
    hrv, base, drop = r["hrv"], r["hrv_7d"], t["hrv_drop_ms"]
    line = base - drop
    clear = at_least(line, 1, strict=True)
    en = (
        f"{name}: last night's HRV {_num_en(hrv, 'ms')} is at or below {_num_en(line, 'ms')} (7-day average "
        f"{_num_en(base, 'ms')} minus {_num_en(drop, 'ms')}). It would clear at {_num_en(clear, 'ms')} or more, {_HELD}."
    )
    rule = f"recovery.hrv <= recovery.hrv_7d - {_fmt_threshold(drop)}"
    return _Rule("recovery.hrv", hrv, line, rule, ">=", clear, en)


def _trend_rule(
    flag_id: str, name: str, r: Mapping[str, Any], ld: Mapping[str, Any], t: Mapping[str, Any], trend: _Trend
) -> _Rule:
    count = int(t["hrv_trend_days"])
    points: List[Tuple[Any, Any]] = [(r["hrv_7d"], (r.get("hrv_range") or {}).get("balanced_low"))]
    points += [p for p in list(trend or [])[1:count] if p is not None]
    weekly, low = points[0]
    clear = at_least(low, 1, strict=False)
    en = (
        f"{name}: Garmin's 7-day HRV average was below the low end of the balanced range on each of {count} days; "
        f"today {_num_en(weekly, 'ms')} against {_num_en(low, 'ms')}. With the earlier days as they were, this flag "
        f"would have cleared with today's average at {_num_en(clear, 'ms')} or more."
    )
    rule = f"recovery.hrv_7d < recovery.hrv_range.balanced_low on each of {count} days"
    return _Rule("recovery.hrv_7d", weekly, low, rule, ">=", clear, en, _days(points, 1))


def _rhr_rule(
    flag_id: str, name: str, r: Mapping[str, Any], ld: Mapping[str, Any], t: Mapping[str, Any], trend: _Trend
) -> _Rule:
    rhr, base, rise = r["rhr"], r["rhr_7d"], t["rhr_rise_bpm"]
    line = base + rise
    clear = at_most(line, 1, strict=True)
    en = (
        f"{name}: resting HR {_num_en(rhr, 'bpm')} is at or above {_num_en(line, 'bpm')} (7-day average "
        f"{_num_en(base, 'bpm')} plus {_num_en(rise, 'bpm')}). It would clear at {_num_en(clear, 'bpm')} or less, {_HELD}."
    )
    rule = f"recovery.rhr >= recovery.rhr_7d + {_fmt_threshold(rise)}"
    return _Rule("recovery.rhr", rhr, line, rule, "<=", clear, en)


def _sleep_rule(
    flag_id: str, name: str, r: Mapping[str, Any], ld: Mapping[str, Any], t: Mapping[str, Any], trend: _Trend
) -> _Rule:
    slept, line = r["sleep_hours"], t["sleep_h"]
    clear = at_least(line, 0.01, strict=False)
    under = _fmt_threshold(line)
    if flag_id == "short_sleep":
        en = f"{name}: {_num_en(slept, 'h')} of sleep is under {under} h. It would clear at {_num_en(clear, 'h')} or more."
        rule = f"recovery.sleep_hours < {under}, when sleep_debt does not fire"
        return _Rule("recovery.sleep_hours", slept, line, rule, ">=", clear, en)
    prev = r["sleep_hours_prev"]
    en = (
        f"{name}: under {under} h of sleep two nights in a row (last night {_num_en(slept, 'h')}, the night before "
        f"{_num_en(prev, 'h')}). With the night before as it was, this flag would have cleared with last night's "
        f"sleep at {_num_en(clear, 'h')} or more."
    )
    rule = f"recovery.sleep_hours < {under} and recovery.sleep_hours_prev < {under}"
    return _Rule("recovery.sleep_hours", slept, line, rule, ">=", clear, en, _days([(slept, line), (prev, line)], 0.01))


def _readiness_rule(
    flag_id: str, name: str, r: Mapping[str, Any], ld: Mapping[str, Any], t: Mapping[str, Any], trend: _Trend
) -> _Rule:
    score, line = r["readiness"], t["readiness"]
    clear = at_least(line, 1, strict=False)
    en = f"{name}: Training Readiness {_num_en(score)} is under {_num_en(line)}. It would clear at {_num_en(clear)} or more."
    return _Rule("recovery.readiness", score, line, f"recovery.readiness < {_fmt_threshold(line)}", ">=", clear, en)


def _ratio_rule(
    flag_id: str, name: str, r: Mapping[str, Any], ld: Mapping[str, Any], t: Mapping[str, Any], trend: _Trend
) -> _Rule:
    acwr = ld["acwr"]
    line = t["acwr_red"] if flag_id == "load_spike" else t["acwr_yellow"]
    clear = at_most(line, 0.01, strict=False)
    if flag_id == "load_spike":
        en = (
            f"{name}: ACWR {_num_en(acwr)} is above {_num_en(line)} (Garmin sent no ACWR status). It would clear at "
            f"{_num_en(clear)} or less; above {_num_en(t['acwr_yellow'])}, load_rising would fire instead."
        )
        rule = f"load.acwr > {_fmt_threshold(line)}, when load.acwr_status is null"
    else:
        en = f"{name}: ACWR {_num_en(acwr)} is above {_num_en(line)}. It would clear at {_num_en(clear)} or less."
        rule = f"load.acwr > {_fmt_threshold(line)}, when load_spike does not fire"
    return _Rule("load.acwr", acwr, line, rule, "<=", clear, en)


def _recovery_rule(
    flag_id: str, name: str, r: Mapping[str, Any], ld: Mapping[str, Any], t: Mapping[str, Any], trend: _Trend
) -> _Rule:
    hours, line = r["recovery_hours"], t["recovery_h"]
    clear = at_most(line, 0.1, strict=True)
    en = (
        f"{name}: {_num_en(hours, 'h')} of recovery time left is {_num_en(line, 'h')} or more, with a hard or long "
        f"workout still to do today. It would clear at {_num_en(clear, 'h')} or less, or with no hard or long workout "
        f"left today."
    )
    rule = f"recovery.recovery_hours >= {_fmt_threshold(line)}, with a hard or long workout still to do today"
    return _Rule("recovery.recovery_hours", hours, line, rule, "<=", clear, en)


def _status_entry(name: str, status: str) -> Dict[str, Any]:
    """load_spike from Garmin's ACWR status: a category, so no threshold, margin or smallest change."""
    spikes = " or ".join(ACWR_SPIKE_STATUSES)
    return {
        "id": "load_spike",
        "value": status,
        "threshold": None,
        "margin": None,
        "unit": None,
        "rule": f"load.acwr_status is {spikes}",
        "to_clear": None,
        "to_clear_none": NO_CLEAR_GARMIN_STATUS,
        "en": (
            f"{name}: Garmin's ACWR status is {status}. The rule reads Garmin's status, a category Garmin sets, not a "
            f"number, so there is no smallest change; it clears when the status is not {spikes}."
        ),
    }


_EXPLAINERS: Dict[str, Callable[..., _Rule]] = {
    "low_hrv": _hrv_rule,
    "hrv_low_trend": _trend_rule,
    "high_rhr": _rhr_rule,
    "short_sleep": _sleep_rule,
    "sleep_debt": _sleep_rule,
    "low_readiness": _readiness_rule,
    "load_spike": _ratio_rule,
    "load_rising": _ratio_rule,
    "recovery_incomplete": _recovery_rule,
}


def explain_rules(
    recovery: Mapping[str, Any],
    load: Mapping[str, Any],
    hrv_trend: Optional[Sequence[Optional[Tuple[int, int]]]],
    flags: Sequence[Mapping[str, Any]],
    thresholds: Mapping[str, Any] = THRESHOLDS,
) -> List[Dict[str, Any]]:
    """The explain pack (1.3.2, "explain"): one entry per fired flag, in FLAG_LEVELS order; [] with no flag.

    Each entry gives the value the rule compared, the threshold it was compared with (baselines applied), the
    margin past it (>= 0, in the input's unit), the exact comparison, the smallest change of one input that would
    clear the flag with the other values held (on the step the input is reported at, EXPLAIN_INPUTS), or
    to_clear_none when there is none, and a sentence. Rules in range get no entry: in_range already says they
    found nothing, and a margin there would read as "close to the limit". It reads what evaluate_rules read and
    decides nothing: flags, level and in_range come from evaluate_rules alone."""
    t, r, ld = thresholds, recovery, load
    fired_ids = {str(f.get("id")) for f in flags}
    out: List[Dict[str, Any]] = []
    for flag_id in FLAG_LEVELS:
        if flag_id not in fired_ids:
            continue
        name = flag_label(flag_id, dict(t)).split(":")[0]
        if flag_id == "load_spike" and ld.get("acwr_status") is not None:
            out.append(_status_entry(name, str(ld["acwr_status"])))
            continue
        out.append(_entry(flag_id, _EXPLAINERS[flag_id](flag_id, name, r, ld, t, hrv_trend)))
    return out
