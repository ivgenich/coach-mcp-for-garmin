"""Own-history backtest: the daily flags and a candidate illness rule, replayed over one athlete's stored days.

An offline script, standard library only. It reads a file exported from the server's own Postgres
(lab/backtest_export.sql), never Garmin, never the network, and writes a markdown report and a JSON file to
the folder you name. It changes no advice: the flags come from the server's own rules
(daily_status.evaluate_rules over the stored day numbers, as history_extract.day_flags does), and the
illness rule is a candidate that runs here only.

    psql "$DATABASE_URL" -At -f lab/backtest_export.sql > ~/backtest/history.jsonl
    python3 lab/backtest.py ~/backtest/history.jsonl --out ~/backtest/report

The numbers are counts with Wilson 95% intervals. They say how often a flag fired and what the athlete
reported on that day and the next; they never say that a flag caused or predicted anything. What they can
and cannot say: docs/backtest.md. Nothing here prints a health value: the terminal gets counts only, and the
report holds counts, rates and dates.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import statistics
import subprocess
import sys
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
EXT = os.path.join(REPO, "ext")
if os.path.isdir(EXT) and EXT not in sys.path:
    sys.path.insert(0, EXT)

import daily_status as ds  # noqa: E402  (standard library only, no Garmin, MCP or database)
import history_extract as hx  # noqa: E402

FORMAT = "coach-backtest-report"
FORMAT_VERSION = 1
EXPORT_FORMAT = "coach-backtest-export"
TABLES = ("days", "checkins", "day_feedback", "plan_feedback")

# The daily flags history.days can feed: the rest need numbers it does not store (history_extract.day_flags).
FLAGS = tuple(ds.FLAG_LEVELS)
NOT_STORED = {
    "low_readiness": "Training Readiness is not stored per day",
    "load_spike": "the daily ACWR and its status are not stored per day (history.weeks keeps one per week)",
    "load_rising": "the daily ACWR is not stored per day (history.weeks keeps one per week)",
    "recovery_incomplete": "recovery hours and the day's planned workouts are not stored",
}
ANY_FLAG = "any_flag"

# What followed, stated in one place. Bump the version when a definition changes.
# Each outcome is True, False, or None (not known that day: no record, or the field was not answered).
OUTCOMES_VERSION = 1
OUTCOMES = {
    "feel_low": "same day: check-in feel 1 or 2 (of 5)",
    "legs_heavy_or_sore": "same day: check-in legs heavy or sore",
    "symptoms": "same day: check-in symptoms nose_throat or chest_fever_aches",
    "next_feel_low": "next day: check-in feel 1 or 2",
    "next_symptoms": "next day: check-in symptoms nose_throat or chest_fever_aches",
    "next_pain": f"next day: pain {ds.PAIN_CAP_THRESHOLD} or more logged (check-in, log_feedback by date, or a plan session)",
    "next_hrv_below_avg": "next day: overnight HRV below Garmin's 7-day HRV average",
}
OUTCOMES_NOT_STORED = {"next_readiness": "Training Readiness is not stored per day"}

# The candidate illness rule (report-only; never part of the daily status). Bump the version on any change.
ILLNESS_RULE: Dict[str, Any] = {
    "version": 1,
    "baseline_days": 28,  # the athlete's own baseline: the median of the 28 days before the day
    "baseline_min_days": 14,  # at least this many of them with a value
    "rhr_rise_bpm": 4,  # resting HR this much or more above the baseline
    "hrv_drop_pct": 15,  # and overnight HRV this many percent or more below the baseline
    "window_days": 3,  # an alert is a hit when symptoms begin in the 3 days after it
}
ILLNESS_SYMPTOMS = ("nose_throat", "chest_fever_aches")
FEW = 20  # fewer days than this in a cell: the report says the rate is too uncertain to read
LABELS_BAR = 150  # the roadmap's bar for learning anything from check-ins (AI-21)
Z = 1.959964  # 95%


class ExportError(ValueError):
    """The export file cannot be read (the message never holds a value from the file)."""


# --- reading the export ------------------------------------------------------------------------------------


def make_private_dir(path: str) -> None:
    """The report folder, owner-only (0700) when this call creates it (security review X12: the reports hold
    the dates of illness episodes and pain)."""
    os.makedirs(path, mode=0o700, exist_ok=True)


def write_private(path: str, text: str) -> None:
    """One report file, owner-only (0600) from its creation; a file already there is replaced and set to 0600."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        if hasattr(os, "fchmod"):
            os.fchmod(fh.fileno(), 0o600)
        fh.write(text)


def _day(value: Any) -> Optional[dt.date]:
    try:
        return dt.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def read_export(lines: Iterable[str]) -> Dict[str, List[Dict[str, Any]]]:
    """JSON lines {"table": name, "rows": [...]} -> rows by table; a table absent from the file is []."""
    out: Dict[str, List[Dict[str, Any]]] = {t: [] for t in TABLES}
    seen = set()
    for n, line in enumerate(lines, 1):
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            raise ExportError(f"line {n} is not JSON") from None
        if not isinstance(item, dict) or item.get("format") != EXPORT_FORMAT:
            raise ExportError(f"line {n} is not a line of lab/backtest_export.sql")
        table, rows = item.get("table"), item.get("rows")
        if table in TABLES and isinstance(rows, list):
            out[table] = [r for r in rows if isinstance(r, dict)]
            seen.add(table)
    out["_tables"] = [{"table": t} for t in TABLES if t in seen]
    return out


def accounts_of(export: Mapping[str, List[Dict[str, Any]]]) -> List[str]:
    return sorted({str(r.get("account_fp")) for t in TABLES for r in export.get(t, []) if r.get("account_fp")})


def pick_account(export: Mapping[str, List[Dict[str, Any]]], prefix: Optional[str]) -> Optional[str]:
    """The one account in the file, or the one whose fingerprint starts with prefix."""
    found = accounts_of(export)
    if prefix:
        found = [a for a in found if a.startswith(prefix)]
    if prefix and not found:
        raise ExportError("no account in the file starts with the --account you gave")
    if len(found) > 1:
        raise ExportError(f"the file holds {len(found)} accounts: pass --account with the start of one fingerprint")
    return found[0] if found else None


def by_day(rows: Iterable[Mapping[str, Any]], account: Optional[str]) -> Dict[dt.date, Dict[str, Any]]:
    out: Dict[dt.date, Dict[str, Any]] = {}
    for r in rows:
        day = _day(r.get("day"))
        if day is not None and (account is None or r.get("account_fp") == account):
            out[day] = dict(r)
    return out


def pain_by_day(export: Mapping[str, List[Dict[str, Any]]], account: Optional[str]) -> Dict[dt.date, int]:
    """The strongest pain logged per day, from log_feedback by date and the plan's own sessions."""
    out: Dict[dt.date, int] = {}
    for table in ("day_feedback", "plan_feedback"):
        for r in export.get(table, []):
            day, pain = _day(r.get("day")), r.get("pain")
            if day is None or (account is not None and r.get("account_fp") != account):
                continue
            if isinstance(pain, int) and not isinstance(pain, bool):
                out[day] = max(out.get(day, 0), pain)
    return out


# --- replaying the daily flags -----------------------------------------------------------------------------


def hrv_of(numbers: Mapping[str, Any]) -> Any:
    """The HRV value the history replay uses (history_extract.day_hrv): last night's, else the sleep's."""
    return hx.day_hrv(numbers)


def replay_day(
    numbers: Mapping[str, Any], prev: Optional[Mapping[str, Any]], prev2: Optional[Mapping[str, Any]]
) -> Dict[str, Any]:
    """One stored day -> {flags: {id: fired | quiet | not_run}, missing: [paths], level}."""
    recovery, trend = hx.day_inputs(numbers, prev, prev2)  # the inputs day_flags builds, from the same code
    quiet: List[str] = []
    fired, missing = ds.evaluate_rules(recovery, {}, None, trend, in_range=quiet)
    ids = {f["id"] for f in fired}
    state = {f: "fired" if f in ids else "quiet" if f in quiet else "not_run" for f in FLAGS}
    # Paths that are absent on every stored day are reported once, as NOT_STORED, not per day.
    own = [p for p in missing if p not in ("recovery.readiness", "load.acwr_status", "load.acwr", "today")]
    return {"flags": state, "missing": own, "level": ds.level_of(fired, recovery)}


def replay(days: Mapping[dt.date, Mapping[str, Any]]) -> Dict[dt.date, Dict[str, Any]]:
    """Every stored day that is not empty; prev / prev2 are the calendar days before (absent: {})."""
    out: Dict[dt.date, Dict[str, Any]] = {}
    for day in sorted(days):
        row = days[day]
        if row.get("empty"):
            continue
        prev = days.get(day - dt.timedelta(days=1), {}).get("numbers")
        prev2 = days.get(day - dt.timedelta(days=2), {}).get("numbers")
        out[day] = replay_day(row.get("numbers") or {}, prev, prev2)
    return out


# --- outcomes ----------------------------------------------------------------------------------------------


def _feel_low(c: Optional[Mapping[str, Any]]) -> Optional[bool]:
    feel = (c or {}).get("feel")
    return None if not isinstance(feel, int) else feel in ds.FEEL_LOW


def _legs_bad(c: Optional[Mapping[str, Any]]) -> Optional[bool]:
    legs = (c or {}).get("legs")
    return None if legs not in ds.CHECKIN_LEGS else legs in ("heavy", "sore")


def symptoms_of(c: Optional[Mapping[str, Any]]) -> Optional[bool]:
    s = (c or {}).get("symptoms")
    return None if s not in ds.CHECKIN_SYMPTOMS else s in ILLNESS_SYMPTOMS


def _pain(c: Optional[Mapping[str, Any]], logged: Optional[int]) -> Optional[bool]:
    values = [p for p in ((c or {}).get("pain"), logged) if isinstance(p, int) and not isinstance(p, bool)]
    return None if not values else max(values) >= ds.PAIN_CAP_THRESHOLD


def _hrv_below(numbers: Optional[Mapping[str, Any]]) -> Optional[bool]:
    n = numbers or {}
    hrv, avg = hrv_of(n), n.get("hrv_7d")
    return None if hrv is None or avg is None else hrv < avg


def outcomes_for(
    day: dt.date,
    checkins: Mapping[dt.date, Mapping[str, Any]],
    pains: Mapping[dt.date, int],
    days: Mapping[dt.date, Mapping[str, Any]],
) -> Dict[str, Optional[bool]]:
    nxt = day + dt.timedelta(days=1)
    c0, c1 = checkins.get(day), checkins.get(nxt)
    n1 = days.get(nxt, {})
    return {
        "feel_low": _feel_low(c0),
        "legs_heavy_or_sore": _legs_bad(c0),
        "symptoms": symptoms_of(c0),
        "next_feel_low": _feel_low(c1),
        "next_symptoms": symptoms_of(c1),
        "next_pain": _pain(c1, pains.get(nxt)),
        "next_hrv_below_avg": None if n1.get("empty") else _hrv_below(n1.get("numbers")),
    }


# --- counting ----------------------------------------------------------------------------------------------


def wilson(k: int, n: int, z: float = Z) -> Optional[Tuple[float, float]]:
    """The Wilson score interval for k of n (None when n is 0)."""
    if n <= 0:
        return None
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4)


def rate(k: int, n: int) -> Dict[str, Any]:
    return {"k": k, "n": n, "rate": round(k / n, 4) if n else None, "ci95": wilson(k, n), "few": n < FEW}


def flag_state(rec: Mapping[str, Any], flag: str) -> str:
    """fired, quiet or not_run; any_flag fires when one of the replayable flags fired."""
    if flag != ANY_FLAG:
        return str(rec["flags"][flag])
    states = rec["flags"].values()
    if "fired" in states:
        return "fired"
    return "quiet" if "quiet" in states else "not_run"


def cross(
    replayed: Mapping[dt.date, Mapping[str, Any]], outcomes: Mapping[dt.date, Mapping[str, Optional[bool]]], flag: str
) -> Dict[str, Any]:
    """One flag against each outcome: the outcome's rate on fired days and on quiet days (known outcome only)."""
    out: Dict[str, Any] = {}
    for name in OUTCOMES:
        cells = {"fired": [0, 0], "quiet": [0, 0]}
        for day, rec in replayed.items():
            state, value = flag_state(rec, flag), outcomes[day][name]
            if state in cells and value is not None:
                cells[state][1] += 1
                cells[state][0] += int(value)
        out[name] = {"when_fired": rate(*cells["fired"]), "when_quiet": rate(*cells["quiet"])}
    return out


def flag_summary(replayed: Mapping[dt.date, Mapping[str, Any]], flag: str) -> Dict[str, Any]:
    states = [flag_state(rec, flag) for rec in replayed.values()]
    ran = sum(1 for s in states if s != "not_run")
    fired = states.count("fired")
    return {
        "days": len(states),
        "ran": ran,
        "fired": fired,
        "not_run": len(states) - ran,
        "fire_rate": rate(fired, ran),
    }


# --- the illness rule --------------------------------------------------------------------------------------


def _baseline(days: Mapping[dt.date, Mapping[str, Any]], day: dt.date, key: str) -> Optional[float]:
    values = []
    for i in range(1, int(ILLNESS_RULE["baseline_days"]) + 1):
        row = days.get(day - dt.timedelta(days=i))
        if row and not row.get("empty"):
            n = row.get("numbers") or {}
            v = hrv_of(n) if key == "hrv" else n.get(key)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                values.append(float(v))
    return statistics.median(values) if len(values) >= int(ILLNESS_RULE["baseline_min_days"]) else None


def illness_alert(days: Mapping[dt.date, Mapping[str, Any]], day: dt.date) -> Optional[bool]:
    """ILLNESS_RULE on one day: True / False, or None when today's values or the baseline are missing."""
    row = days.get(day)
    n = (row or {}).get("numbers") or {}
    rhr, hrv = n.get("rhr"), hrv_of(n)
    base_rhr, base_hrv = _baseline(days, day, "rhr"), _baseline(days, day, "hrv")
    if row is None or row.get("empty") or rhr is None or hrv is None or base_rhr is None or not base_hrv:
        return None
    rhr_up = rhr - base_rhr >= ILLNESS_RULE["rhr_rise_bpm"]
    hrv_down = (base_hrv - hrv) / base_hrv * 100 >= ILLNESS_RULE["hrv_drop_pct"]
    return bool(rhr_up and hrv_down)


def episode_spans(checkins: Mapping[dt.date, Mapping[str, Any]], kinds: Sequence[str]) -> List[Tuple[dt.date, dt.date]]:
    """(first, last) symptom day of each run of days with symptoms of these kinds (one unknown day joins runs)."""
    spans: List[Tuple[dt.date, dt.date]] = []
    open_run = False  # a known day without these symptoms closes the run
    for day in sorted(checkins):
        said = checkins[day].get("symptoms")
        if said not in kinds:
            if said in ds.CHECKIN_SYMPTOMS:
                open_run = False
            continue
        if open_run and (day - spans[-1][1]).days <= 2:
            spans[-1] = (spans[-1][0], day)
        else:
            spans.append((day, day))
        open_run = True
    return spans


def episodes(checkins: Mapping[dt.date, Mapping[str, Any]], kinds: Sequence[str]) -> List[dt.date]:
    """The first day of each run of days with symptoms of these kinds (a gap of one unknown day joins runs)."""
    return [first for first, _ in episode_spans(checkins, kinds)]


def _window(day: dt.date) -> List[dt.date]:
    """The days after an alert that can make it a hit: day+1 .. day+window_days (never the day itself)."""
    return [day + dt.timedelta(days=i) for i in range(1, int(ILLNESS_RULE["window_days"]) + 1)]


def alert_runs(alerts: Sequence[dt.date]) -> List[List[dt.date]]:
    """Alert days on consecutive dates, merged: one run is one alert to the athlete."""
    runs: List[List[dt.date]] = []
    for day in sorted(alerts):
        if runs and (day - runs[-1][-1]).days == 1:
            runs[-1].append(day)
        else:
            runs.append([day])
    return runs


def score_illness(
    days: Mapping[dt.date, Mapping[str, Any]], checkins: Mapping[dt.date, Mapping[str, Any]], kinds: Sequence[str]
) -> Dict[str, Any]:
    """The rule's alerts against the symptom check-ins of these kinds, as an early warning.

    Only days before an illness count: a day inside an episode (its first to its last symptom day) is skipped,
    so an alert while symptoms are already there is never a hit. A day is scored when the rule could run and
    the symptoms are known on at least one of the window_days after it. A scored alert is a hit when one of
    those days had symptoms (a new episode began), else a false alarm. Alerts are counted per day and per run
    (consecutive alert days merged into one). An episode is detected when an alert fell in the window_days
    before its first day; an episode with none of the window_days before it scored (not stored, no values, no
    baseline, or inside an earlier episode) is not scorable: it is counted apart and left out of
    episodes_detected."""
    spans = episode_spans(checkins, kinds)
    inside = {first + dt.timedelta(days=i) for first, last in spans for i in range((last - first).days + 1)}
    alerts: List[dt.date] = []
    hit_days = set()
    scored_days = set()
    for day in sorted(days):
        alert = illness_alert(days, day)
        said = [checkins[d]["symptoms"] for d in _window(day) if symptoms_of(checkins.get(d)) is not None]
        if alert is None or day in inside or not said:
            continue
        scored_days.add(day)
        if alert:
            alerts.append(day)
            if any(s in kinds for s in said):
                hit_days.add(day)
    runs = alert_runs(alerts)
    run_hits = sum(1 for run in runs if any(day in hit_days for day in run))
    alert_set = set(alerts)
    lead = int(ILLNESS_RULE["window_days"])
    before = {o: [o - dt.timedelta(days=i) for i in range(1, lead + 1)] for o, _ in spans}
    scorable = [o for o, _ in spans if any(day in scored_days for day in before[o])]
    found = sum(1 for o in scorable if any(day in alert_set for day in before[o]))
    hits = len(hit_days)
    scored = len(scored_days)
    false_alarms = len(alerts) - hits
    return {
        "symptoms": list(kinds),
        "days_scored": scored,
        "alerts": len(alerts),
        "hits": hits,
        "false_alarms": false_alarms,
        "false_alarms_per_100_days": round(100 * false_alarms / scored, 2) if scored else None,
        "ppv": rate(hits, len(alerts)),
        "alert_runs": len(runs),
        "alert_run_hits": run_hits,
        "ppv_runs": rate(run_hits, len(runs)),
        "episodes": len(spans),
        "episodes_not_scorable": len(spans) - len(scorable),
        "episodes_detected": rate(found, len(scorable)),
    }


# --- coverage ----------------------------------------------------------------------------------------------


def ranges(dates: Iterable[dt.date]) -> List[str]:
    """Dates as compact ranges: "2026-09-01..2026-09-03", "2026-09-07"."""
    out: List[str] = []
    run: List[dt.date] = []
    for d in sorted(set(dates)):
        if run and (d - run[-1]).days == 1:
            run.append(d)
            continue
        if run:
            out.append(_range_text(run))
        run = [d]
    if run:
        out.append(_range_text(run))
    return out


def _range_text(run: List[dt.date]) -> str:
    return run[0].isoformat() if len(run) == 1 else f"{run[0].isoformat()}..{run[-1].isoformat()}"


def coverage(
    days: Mapping[dt.date, Mapping[str, Any]], replayed: Mapping[dt.date, Mapping[str, Any]]
) -> Dict[str, Any]:
    """Which days could be replayed, which only in part, and why (the missing inputs, as status paths)."""
    if not days:
        return {"first": None, "last": None, "days_in_range": 0}
    first, last = min(days), max(days)
    span = [first + dt.timedelta(days=i) for i in range((last - first).days + 1)]
    no_row = [d for d in span if d not in days]
    empty = [d for d in span if d in days and days[d].get("empty")]
    full: List[dt.date] = []
    part: List[dt.date] = []
    none: List[dt.date] = []
    why: Dict[str, List[dt.date]] = {}
    for day, rec in replayed.items():
        ran = [f for f in FLAGS if f not in NOT_STORED and rec["flags"][f] != "not_run"]
        (full if len(ran) == len(FLAGS) - len(NOT_STORED) else part if ran else none).append(day)
        for path in rec["missing"]:
            why.setdefault(path, []).append(day)
    return {
        "first": first.isoformat(),
        "last": last.isoformat(),
        "days_in_range": len(span),
        "replayed_fully": len(full),
        "replayed_in_part": len(part),
        "not_replayed": len(none) + len(no_row) + len(empty),
        "no_stored_row": ranges(no_row),
        "empty_days": ranges(empty),
        "no_input_at_all": ranges(none),
        "missing_inputs": {p: {"days": len(ds_), "dates": ranges(ds_)} for p, ds_ in sorted(why.items())},
        "flags_never_replayable": dict(NOT_STORED),
    }


# --- the report --------------------------------------------------------------------------------------------


def backtest(export: Mapping[str, List[Dict[str, Any]]], account: Optional[str] = None) -> Dict[str, Any]:
    """The whole report as data (no raw values: counts, rates, intervals and dates)."""
    days = by_day(export.get("days", []), account)
    checkins = by_day(export.get("checkins", []), account)
    pains = pain_by_day(export, account)
    replayed = replay(days)
    outcomes = {d: outcomes_for(d, checkins, pains, days) for d in replayed}
    labels = sum(1 for c in checkins.values() if _feel_low(c) is not None or symptoms_of(c) is not None)
    rows = [f for f in FLAGS if f not in NOT_STORED] + [ANY_FLAG]
    return {
        "format": FORMAT,
        "version": FORMAT_VERSION,
        "daily_rules_version": ds.RULES_VERSION,
        "history_rules_version": list(hx.RULES_VERSION),
        "outcomes_version": OUTCOMES_VERSION,
        "illness_rule": dict(ILLNESS_RULE),
        "tables": [t["table"] for t in export.get("_tables", [])],
        "coverage": coverage(days, replayed),
        "checkin_days": len(checkins),
        "checkin_labels": labels,
        "labels_bar": LABELS_BAR,
        "outcomes": dict(OUTCOMES),
        "outcomes_not_stored": dict(OUTCOMES_NOT_STORED),
        "flags": {f: {**flag_summary(replayed, f), "outcomes": cross(replayed, outcomes, f)} for f in rows},
        "illness": {
            "any": score_illness(days, checkins, ILLNESS_SYMPTOMS),
            "chest_fever_aches": score_illness(days, checkins, ("chest_fever_aches",)),
        },
    }


def _pct(r: Mapping[str, Any]) -> str:
    if not r["n"]:
        return "-"
    lo, hi = r["ci95"]
    text = f"{r['k']}/{r['n']} = {100 * r['rate']:.0f}% ({100 * lo:.0f}-{100 * hi:.0f}%)"
    return text + " *" if r["few"] else text


def _coverage_md(cov: Mapping[str, Any]) -> List[str]:
    if not cov.get("days_in_range"):
        return ["No stored days in the file: nothing could be replayed."]
    lines = [
        f"Stored days {cov['first']} to {cov['last']} ({cov['days_in_range']} days): replayed fully "
        f"{cov['replayed_fully']}, in part {cov['replayed_in_part']}, not at all {cov['not_replayed']}.",
        "",
        "Flags that can never be replayed from the stored days:",
        "",
    ]
    lines += [f"- `{f}`: {why}" for f, why in cov["flags_never_replayable"].items()]
    lines += ["", "Days the replay could not use, and why:", ""]
    lines.append(f"- no stored row: {', '.join(cov['no_stored_row']) or 'none'}")
    lines.append(f"- empty (no source had a value): {', '.join(cov['empty_days']) or 'none'}")
    lines.append(f"- no rule had its inputs: {', '.join(cov['no_input_at_all']) or 'none'}")
    for path, m in cov["missing_inputs"].items():
        unit = "day" if m["days"] == 1 else "days"
        lines.append(f"- `{path}` missing on {m['days']} {unit}: {', '.join(m['dates'])}")
    return lines


def _flags_md(report: Mapping[str, Any]) -> List[str]:
    lines = ["| Flag | Ran on | Fired | Fire rate |", "|---|---|---|---|"]
    for f, s in report["flags"].items():
        lines.append(f"| `{f}` | {s['ran']} days | {s['fired']} | {_pct(s['fire_rate'])} |")
    for name, text in report["outcomes"].items():
        lines += ["", f"**{name}** ({text}): share of days with it, when the flag fired and when it was quiet", ""]
        lines += ["| Flag | When fired | When quiet |", "|---|---|---|"]
        for f, s in report["flags"].items():
            o = s["outcomes"][name]
            lines.append(f"| `{f}` | {_pct(o['when_fired'])} | {_pct(o['when_quiet'])} |")
    return lines


def _illness_md(report: Mapping[str, Any]) -> List[str]:
    r = report["illness_rule"]
    lines = [
        f"Candidate rule v{r['version']} (report-only, never in the daily status): resting HR {r['rhr_rise_bpm']} bpm or "
        f"more above, and overnight HRV {r['hrv_drop_pct']}% or more below, the median of the athlete's own "
        f"{r['baseline_days']} days before (at least {r['baseline_min_days']} with a value). A hit: symptoms "
        f"begin in the {r['window_days']} days after the alert. Days already inside an illness are not scored. "
        "A run is consecutive alert days, counted as one alert. An episode with none of the "
        f"{r['window_days']} days before it scored is not scorable: it is left out of Episodes found and "
        "counted in Not scorable.",
        "",
        "| Symptoms | Days scored | Alert days | Hits | False alarms per 100 days | PPV per day | Alert runs "
        "| PPV per run | Episodes found | Not scorable |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for name, s in report["illness"].items():
        per100 = "-" if s["false_alarms_per_100_days"] is None else f"{s['false_alarms_per_100_days']:.1f}"
        lines.append(
            f"| {name} | {s['days_scored']} | {s['alerts']} | {s['hits']} | {per100} | {_pct(s['ppv'])} "
            f"| {s['alert_runs']} | {_pct(s['ppv_runs'])} | {_pct(s['episodes_detected'])} "
            f"| {s['episodes_not_scorable']} |"
        )
    lines += [
        "",
        "For scale: published wearable illness alerts (a trained model on a Fitbit, not a threshold rule) had a "
        "positive predictive value of about 4% (COVID) to 9% (any respiratory infection), with false alarms on "
        "about 2% of days. A rule like this one has no direct support in the literature.",
    ]
    return lines


def render_md(report: Mapping[str, Any]) -> str:
    labels, bar = report["checkin_labels"], report["labels_bar"]
    lines = [
        "# Own-history backtest",
        "",
        f"Daily rules v{report['daily_rules_version']} replayed over the stored days (the history replay, "
        f"history rules {report['history_rules_version']}); outcomes v{report['outcomes_version']}. "
        f"Tables in the export: {', '.join(report['tables']) or 'none'}.",
        "",
        "Counts with Wilson 95% intervals. They show what the athlete reported on flagged and quiet days. "
        "They do not show that a flag caused anything, or that it predicts injury or illness. A flag that "
        "disagrees with how the athlete felt is not thereby wrong. `*` marks a cell with fewer than "
        f"{FEW} days: too few to read. Training data only, not medical advice.",
        "",
        f"Check-in days: {report['checkin_days']}; with a feel or symptoms answer: {labels} "
        f"({'at or above' if labels >= bar else 'below'} the {bar} the roadmap asks for before learning from them).",
        "",
        "## Coverage",
        "",
        *_coverage_md(report["coverage"]),
        "",
        "## Flags",
        "",
        *_flags_md(report),
        "",
        "Not stored, so not counted: "
        + "; ".join(f"`{k}` ({v})" for k, v in report["outcomes_not_stored"].items())
        + ".",
        "",
        "## Illness watch (candidate rule)",
        "",
        *_illness_md(report),
        "",
    ]
    return "\n".join(lines)


def _git_common_dir() -> Optional[str]:
    """The shared .git folder of this checkout (a worktree's main repository), or None without git."""
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"], cwd=REPO, capture_output=True, text=True, timeout=10, check=True
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return os.path.join(REPO, out) if out else None


def _repo_roots() -> List[str]:
    """This checkout, and the main repository when this is a worktree of it."""
    roots = [os.path.realpath(REPO)]
    common = _git_common_dir()
    if common:
        main = os.path.dirname(os.path.realpath(common))
        if main not in roots:
            roots.append(main)
    return roots


def _same(a: str, b: str) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _inside_repo(path: str) -> bool:
    """True when `path` is a repository root or lies under one. The nearest folder of `path` that exists, and each
    folder above it, is compared with the roots as a file (os.path.samefile), so another letter case on a
    case-insensitive volume (macOS by default) or another name for the same folder does not get past it."""
    real = os.path.realpath(path)
    roots = _repo_roots()
    if any(real == root or real.startswith(root + os.sep) for root in roots):
        return True
    current = real
    while not os.path.exists(current) and os.path.dirname(current) != current:
        current = os.path.dirname(current)
    while True:
        if any(_same(current, root) for root in roots):
            return True
        parent = os.path.dirname(current)
        if parent == current:
            return False
        current = parent


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Replay the daily flags over your own stored days (offline).")
    p.add_argument("export", help="the file lab/backtest_export.sql wrote")
    p.add_argument("--out", required=True, help="a folder outside the repository for backtest.md and backtest.json")
    p.add_argument("--account", help="the start of the account fingerprint, when the file holds more than one")
    args = p.parse_args(argv)
    if _inside_repo(args.out):
        print("backtest: --out must be outside the repository, so your data is never committed", file=sys.stderr)
        return 2
    try:
        with open(args.export, encoding="utf-8") as fh:
            export = read_export(fh)
        account = pick_account(export, args.account)
    except (OSError, ExportError) as exc:
        print(f"backtest: cannot read the export: {exc}", file=sys.stderr)
        return 2
    report = backtest(export, account)
    make_private_dir(args.out)
    write_private(os.path.join(args.out, "backtest.json"), json.dumps(report, indent=2, sort_keys=True) + "\n")
    write_private(os.path.join(args.out, "backtest.md"), render_md(report))
    cov = report["coverage"]
    print(
        f"backtest: {cov.get('days_in_range', 0)} days, {cov.get('replayed_fully', 0)} replayed fully, "
        f"{report['checkin_days']} check-in days; wrote backtest.md and backtest.json"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
