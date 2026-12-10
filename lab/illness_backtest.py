"""Illness watch backtest (roadmap R-02): candidate illness rules replayed over one athlete's stored days.

An offline script, standard library only. It reads the file lab/backtest_export.sql writes (or the same lines on
stdin, so nothing needs to land on disk), never Garmin, never the network, and writes a markdown report and a
JSON file to the folder you name. Nothing in the server reads it: no tool, no advice and no rules version
changes. The rules run here only, until a backtest shows how often they would fire.

    psql "$DATABASE_URL" -At -f lab/backtest_export.sql | python3 lab/illness_backtest.py - --out ~/backtest/illness

Each rule compares the morning's numbers with the athlete's own trailing baseline: the median of the days
before that morning, never the day itself or a later one. The labels are the morning check-in's symptom answers
(kept 90 days), so they are few. The report holds counts and dates only, never a health value. What it can and
cannot say: docs/backtest.md, "Illness watch backtest".
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import statistics
import sys
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import backtest as bt  # the export reader, the account pick, the episodes and the counting (same folder)
import daily_status as ds  # backtest put ext/ on sys.path (standard library only)

FORMAT = "coach-illness-backtest-report"
FORMAT_VERSION = 1

# The morning's numbers each rule can read: the stored day field, the direction that counts (+1 up, -1 down)
# and the parameter that holds the margin. All three come from the night filed under the day (sleep, HRV
# source) or Garmin's daily resting HR. Why these signals: resting HR above the person's own baseline before
# symptoms (Mishra et al., Nat Biomed Eng 2020; Radin et al., Lancet Digit Health 2020), and night breathing
# rate up (Miller et al., PNAS 2020; Natarajan et al., npj Digit Med 2020). The margins below are choices for
# this backtest, not values from those papers.
SIGNALS: Dict[str, Tuple[str, int, str]] = {
    "rhr": ("rhr", 1, "rhr_rise_bpm"),
    "resp": ("resp_sleep_avg", 1, "resp_rise_brpm"),
    "spo2": ("spo2_avg", -1, "spo2_drop_pts"),
}

# Fixed defaults. Bump "version" on any change, so two reports with the same version mean the same rules.
PARAMS: Dict[str, Any] = {
    "version": 1,
    "baseline_days": 28,  # the baseline: the median of the 28 days before the morning
    "baseline_min_days": 14,  # at least this many of them with a value, else the rule does not run
    "rhr_rise_bpm": 4,  # resting HR this much or more above its baseline (as lab/backtest.py's rule v1)
    "resp_rise_brpm": 1.0,  # night breathing rate this many breaths a minute or more above its baseline
    "spo2_drop_pts": 2,  # night average SpO2 this many points or more below its baseline
    "lead_days": 3,  # an alert counts toward an illness that begins in the 3 days after it
}
# Each rule: resting HR up, and "also" (none, resp, spo2, resp_or_spo2, resp_and_spo2), on "days" mornings in
# a row (1 or 2; with 2 the rule fires on the second morning).
RULES: Dict[str, Dict[str, Any]] = {
    "rhr_only": {"also": "none", "days": 1},
    "rhr_resp": {"also": "resp", "days": 1},
    "rhr_spo2": {"also": "spo2", "days": 1},
    "rhr_resp_or_spo2": {"also": "resp_or_spo2", "days": 1},
    "rhr_resp_2d": {"also": "resp", "days": 2},
    "rhr_resp_or_spo2_2d": {"also": "resp_or_spo2", "days": 2},
}
ALSO = {
    "none": ((), "all"),
    "resp": (("resp",), "all"),
    "spo2": (("spo2",), "all"),
    "resp_or_spo2": (("resp", "spo2"), "any"),
    "resp_and_spo2": (("resp", "spo2"), "all"),
}
SYMPTOM_SETS = {"any": ("nose_throat", "chest_fever_aches"), "chest_fever_aches": ("chest_fever_aches",)}
RETENTION_DAYS = 90  # check-ins are kept 90 days (ext/checkin_store.py)


class RulesError(ValueError):
    """The --rules file is not valid (the message names the key, never a value from the data)."""


# --- the rules file ----------------------------------------------------------------------------------------


def _number(key: str, value: Any, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise RulesError(f"{key} must be a number from {low} to {high}")
    return value


def _check_rules(rules: Any) -> Dict[str, Dict[str, Any]]:
    if not isinstance(rules, dict) or not rules:
        raise RulesError("rules must be an object with at least one rule")
    out: Dict[str, Dict[str, Any]] = {}
    for name, rule in rules.items():
        if not isinstance(name, str) or not name.replace("_", "").isalnum() or len(name) > 40:
            raise RulesError("a rule name must be letters, digits and _ (at most 40)")
        if not isinstance(rule, dict) or set(rule) - {"also", "days"}:
            raise RulesError(f"rule {name}: only also and days")
        also, days = rule.get("also", "none"), rule.get("days", 1)
        if also not in ALSO or days not in (1, 2) or isinstance(days, bool):
            raise RulesError(f"rule {name}: also is one of {', '.join(ALSO)}; days is 1 or 2")
        out[name] = {"also": also, "days": days}
    return out


def load_rules(raw: Optional[Mapping[str, Any]]) -> Tuple[Dict[str, Any], Dict[str, Dict[str, Any]]]:
    """The defaults, with the file's {"params": {...}, "rules": {...}} on top (rules replace the default set)."""
    params, rules = dict(PARAMS), {k: dict(v) for k, v in RULES.items()}
    if raw is None:
        return params, rules
    if not isinstance(raw, dict) or set(raw) - {"params", "rules"}:
        raise RulesError("the file holds an object with params and rules only")
    limits = {
        "baseline_days": (7, 120),
        "baseline_min_days": (3, 120),
        "rhr_rise_bpm": (0, 30),
        "resp_rise_brpm": (0, 10),
        "spo2_drop_pts": (0, 10),
        "lead_days": (1, 7),
    }
    given = raw.get("params", {})
    if not isinstance(given, dict) or set(given) - set(limits):
        raise RulesError(f"params takes {', '.join(limits)}")
    for key, value in given.items():
        params[key] = _number(key, value, *limits[key])
    for key in ("baseline_days", "baseline_min_days", "lead_days"):
        if params[key] != int(params[key]):
            raise RulesError(f"{key} must be a whole number")
        params[key] = int(params[key])
    if params["baseline_min_days"] > params["baseline_days"]:
        raise RulesError("baseline_min_days must not exceed baseline_days")
    if given or "rules" in raw:
        params["version"] = "custom"  # a report on changed rules never reads as the default version
    if "rules" in raw:
        rules = _check_rules(raw["rules"])
    return params, rules


# --- the rules, one morning at a time ----------------------------------------------------------------------


def _value(row: Optional[Mapping[str, Any]], field: str) -> Optional[float]:
    if not row or row.get("empty"):
        return None
    v = (row.get("numbers") or {}).get(field)
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def baseline(
    days: Mapping[dt.date, Mapping[str, Any]], day: dt.date, field: str, params: Mapping[str, Any]
) -> Optional[float]:
    """The median of the field over the baseline_days before `day` (never `day` or later), or None when fewer
    than baseline_min_days of them have a value."""
    values = [_value(days.get(day - dt.timedelta(days=i)), field) for i in range(1, int(params["baseline_days"]) + 1)]
    known = [v for v in values if v is not None]
    return statistics.median(known) if len(known) >= int(params["baseline_min_days"]) else None


def signal(
    days: Mapping[dt.date, Mapping[str, Any]], day: dt.date, name: str, params: Mapping[str, Any]
) -> Tuple[Optional[bool], Optional[str]]:
    """One signal on one morning: (True / False, None), or (None, why it could not run)."""
    field, sign, margin = SIGNALS[name]
    row = days.get(day)
    if row is None:
        return None, "no_row"
    if row.get("empty"):
        return None, "empty_day"
    today = _value(row, field)
    if today is None:
        return None, f"{name}_missing"
    base = baseline(days, day, field, params)
    if base is None:
        return None, f"{name}_baseline_short"
    return sign * (today - base) >= params[margin], None


def _all(values: Sequence[Optional[bool]]) -> Optional[bool]:
    """And with unknowns: one False settles it, else one unknown leaves it unknown."""
    if False in values:
        return False
    return None if None in values else True


def _any(values: Sequence[Optional[bool]]) -> Optional[bool]:
    if True in values:
        return True
    return None if None in values else False


def _morning(
    days: Mapping[dt.date, Mapping[str, Any]], day: dt.date, rule: Mapping[str, Any], params: Mapping[str, Any]
) -> Tuple[Optional[bool], List[str]]:
    names, how = ALSO[rule["also"]]
    rhr, why_rhr = signal(days, day, "rhr", params)
    others = [signal(days, day, n, params) for n in names]
    also = (_any if how == "any" else _all)([v for v, _ in others]) if others else True
    value = _all([rhr, also])
    why = [w for v, w in [(rhr, why_rhr), *others] if v is None and w] if value is None else []
    return value, why


def rule_on(
    days: Mapping[dt.date, Mapping[str, Any]], day: dt.date, rule: Mapping[str, Any], params: Mapping[str, Any]
) -> Tuple[Optional[bool], List[str]]:
    """A rule on one morning: True / False, or None with the reasons. It reads only `day` and the days before."""
    results = [_morning(days, day - dt.timedelta(days=i), rule, params) for i in range(int(rule["days"]))]
    value = _all([v for v, _ in results])
    why = sorted({w for v, ws in results if v is None for w in ws}) if value is None else []
    return value, why


# --- scoring against the check-ins -------------------------------------------------------------------------


def _span(first: dt.date, last: dt.date) -> List[dt.date]:
    return [first + dt.timedelta(days=i) for i in range((last - first).days + 1)]


def _labelled(checkins: Mapping[dt.date, Mapping[str, Any]]) -> List[dt.date]:
    return sorted(d for d, c in checkins.items() if c.get("symptoms") in ds.CHECKIN_SYMPTOMS)


def _runs_scored(
    runs: List[List[dt.date]], onsets: List[dt.date], labelled: set, lead: int
) -> Dict[str, List[dt.date]]:
    """Each run of alerts: a hit when an illness begins after its first day and at most `lead` days after its
    last, a false alarm when none does and a symptom answer exists on one of those days, else unlabelled."""
    out: Dict[str, List[dt.date]] = {"hit": [], "false_alarm": [], "unlabelled": []}
    for run in runs:
        after = _span(run[0] + dt.timedelta(days=1), run[-1] + dt.timedelta(days=lead))
        if any(o in after for o in onsets):
            out["hit"].append(run[0])
        elif any(d in labelled for d in after):
            out["false_alarm"].append(run[0])
        else:
            out["unlabelled"].append(run[0])
    return out


def _episodes_scored(
    spans: List[Tuple[dt.date, dt.date]], evaluated: set, fires: set, inside: set, lead: int
) -> Dict[str, Any]:
    """Each illness: found (an alert on one of the `lead` mornings before its first symptom day), missed (the
    rule ran on one of them and stayed quiet), or not scorable (it could run on none of them)."""
    found: List[Dict[str, Any]] = []
    missed: List[dt.date] = []
    not_scorable: List[dt.date] = []
    for onset, _ in spans:
        before = [onset - dt.timedelta(days=i) for i in range(lead, 0, -1)]
        before = [d for d in before if d not in inside]
        alerts = [d for d in before if d in fires]
        if alerts:
            found.append({"onset": onset.isoformat(), "lead_days": (onset - alerts[0]).days})
        elif any(d in evaluated for d in before):
            missed.append(onset)
        else:
            not_scorable.append(onset)
    return {"found": found, "missed": missed, "not_scorable": not_scorable}


def score(
    outcome: Mapping[dt.date, Tuple[Optional[bool], List[str]]],
    checkins: Mapping[dt.date, Mapping[str, Any]],
    kinds: Sequence[str],
    lead: int,
) -> Dict[str, Any]:
    """One rule's mornings against the symptom check-ins of these kinds (counts and dates only)."""
    spans = bt.episode_spans(checkins, kinds)
    inside = {d for first, last in spans for d in _span(first, last)}
    evaluated = {d for d, (v, _) in outcome.items() if v is not None}
    fires = {d for d, (v, _) in outcome.items() if v}
    labelled = set(_labelled(checkins))
    runs = bt.alert_runs(sorted(fires - inside))
    by_run = _runs_scored(runs, [o for o, _ in spans], labelled, lead)
    ep = _episodes_scored(spans, evaluated, fires, inside, lead)
    judged = len(by_run["hit"]) + len(by_run["false_alarm"])
    scorable = len(ep["found"]) + len(ep["missed"])
    leads = [f["lead_days"] for f in ep["found"]]
    return {
        "symptoms": list(kinds),
        "episodes": len(spans),
        "episodes_found": bt.rate(len(ep["found"]), scorable),
        "episodes_missed": len(ep["missed"]),
        "episodes_not_scorable": len(ep["not_scorable"]),
        "found": ep["found"],
        "missed_onsets": [d.isoformat() for d in ep["missed"]],
        "not_scorable_onsets": [d.isoformat() for d in ep["not_scorable"]],
        "lead_days_median": statistics.median(leads) if leads else None,
        "alert_runs_before_illness": len(runs),
        "hits": len(by_run["hit"]),
        "false_alarms": len(by_run["false_alarm"]),
        "unlabelled_runs": len(by_run["unlabelled"]),
        "ppv_runs": bt.rate(len(by_run["hit"]), judged),
        "false_alarm_starts": [d.isoformat() for d in by_run["false_alarm"]],
        "fire_days_while_ill": len(fires & inside),
    }


def run_rule(
    days: Mapping[dt.date, Mapping[str, Any]],
    span: List[dt.date],
    checkins: Mapping[dt.date, Mapping[str, Any]],
    rule: Mapping[str, Any],
    params: Mapping[str, Any],
) -> Dict[str, Any]:
    outcome = {d: rule_on(days, d, rule, params) for d in span}
    fires = [d for d, (v, _) in outcome.items() if v]
    evaluated = sum(1 for v, _ in outcome.values() if v is not None)
    why: Dict[str, List[dt.date]] = {}
    for d, (_, reasons) in outcome.items():
        for r in reasons:
            why.setdefault(r, []).append(d)
    lead = int(params["lead_days"])
    return {
        "rule": dict(rule),
        "mornings": len(span),
        "evaluated": evaluated,
        "fire_days": len(fires),
        "fire_runs": len(bt.alert_runs(fires)),
        "fires_per_100_days": round(100 * len(fires) / evaluated, 2) if evaluated else None,
        "fire_dates": bt.ranges(fires),
        "not_evaluated": len(span) - evaluated,
        "missing_inputs": {r: {"days": len(ds_), "dates": bt.ranges(ds_)} for r, ds_ in sorted(why.items())},
        "labels": {name: score(outcome, checkins, kinds, lead) for name, kinds in SYMPTOM_SETS.items()},
    }


def illness_backtest(
    export: Mapping[str, List[Dict[str, Any]]],
    account: Optional[str] = None,
    params: Optional[Mapping[str, Any]] = None,
    rules: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> Dict[str, Any]:
    """The whole report as data: per rule, counts and dates (no raw values)."""
    params = dict(params or PARAMS)
    rules = rules or RULES
    days = bt.by_day(export.get("days", []), account)
    checkins = bt.by_day(export.get("checkins", []), account)
    span = _span(min(days), max(days)) if days else []
    labelled = _labelled(checkins)
    return {
        "format": FORMAT,
        "version": FORMAT_VERSION,
        "params": params,
        "signals": {
            k: {"field": f, "direction": "up" if s > 0 else "down", "margin": m} for k, (f, s, m) in SIGNALS.items()
        },
        "tables": [t["table"] for t in export.get("_tables", [])],
        "first_day": span[0].isoformat() if span else None,
        "last_day": span[-1].isoformat() if span else None,
        "stored_days": sum(1 for d in span if d in days and not days[d].get("empty")),
        "labelled_days": len(labelled),
        "labelled_from": labelled[0].isoformat() if labelled else None,
        "labelled_to": labelled[-1].isoformat() if labelled else None,
        "symptom_days": sum(1 for d in labelled if checkins[d]["symptoms"] in SYMPTOM_SETS["any"]),
        "rules": {name: run_rule(days, span, checkins, rule, params) for name, rule in rules.items()},
    }


# --- the report --------------------------------------------------------------------------------------------


def _pct(r: Mapping[str, Any]) -> str:
    if not r["n"]:
        return "-"
    lo, hi = r["ci95"]
    return f"{r['k']}/{r['n']} ({100 * lo:.0f}-{100 * hi:.0f}%)" + (" *" if r["few"] else "")


def _rule_text(rule: Mapping[str, Any]) -> str:
    also = {
        "none": "",
        "resp": " and breathing rate up",
        "spo2": " and SpO2 down",
        "resp_or_spo2": " and (breathing rate up or SpO2 down)",
        "resp_and_spo2": " and breathing rate up and SpO2 down",
    }[rule["also"]]
    days = "" if rule["days"] == 1 else f", {rule['days']} mornings in a row"
    return f"resting HR up{also}{days}"


def _rules_md(report: Mapping[str, Any]) -> List[str]:
    lines = [
        "| Rule | What | Mornings run | Fire days | Runs | Per 100 days | Not run |",
        "|---|---|---|---|---|---|---|",
    ]
    for name, r in report["rules"].items():
        per100 = "-" if r["fires_per_100_days"] is None else f"{r['fires_per_100_days']:.1f}"
        lines.append(
            f"| `{name}` | {_rule_text(r['rule'])} | {r['evaluated']} | {r['fire_days']} | {r['fire_runs']} "
            f"| {per100} | {r['not_evaluated']} |"
        )
    return lines


def _labels_md(report: Mapping[str, Any], kind: str) -> List[str]:
    lines = [
        "| Rule | Illnesses | Found | Missed | Not scorable | Median lead (days) | Alert runs | Hits | False alarms "
        "| Unlabelled | PPV per run | Fire days while ill |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for name, r in report["rules"].items():
        s = r["labels"][kind]
        lead = "-" if s["lead_days_median"] is None else f"{s['lead_days_median']:g}"
        lines.append(
            f"| `{name}` | {s['episodes']} | {_pct(s['episodes_found'])} | {s['episodes_missed']} "
            f"| {s['episodes_not_scorable']} | {lead} | {s['alert_runs_before_illness']} | {s['hits']} "
            f"| {s['false_alarms']} | {s['unlabelled_runs']} | {_pct(s['ppv_runs'])} | {s['fire_days_while_ill']} |"
        )
    return lines


def _dates_md(report: Mapping[str, Any]) -> List[str]:
    lines: List[str] = []
    for name, r in report["rules"].items():
        s = r["labels"]["any"]
        found = ", ".join(f"{f['onset']} ({f['lead_days']} d)" for f in s["found"]) or "none"
        lines += [
            f"**`{name}`**",
            "",
            f"- fired: {', '.join(r['fire_dates']) or 'never'}",
            f"- illnesses found (lead): {found}",
            f"- missed: {', '.join(s['missed_onsets']) or 'none'}; not scorable: {', '.join(s['not_scorable_onsets']) or 'none'}",
            f"- false alarms starting: {', '.join(s['false_alarm_starts']) or 'none'}",
        ]
        lines += [f"- `{why}` on {m['days']} days: {', '.join(m['dates'])}" for why, m in r["missing_inputs"].items()]
        lines.append("")
    return lines


def render_md(report: Mapping[str, Any]) -> str:
    p = report["params"]
    lines = [
        "# Illness watch backtest",
        "",
        f"Rules version {p['version']}. Stored days {report['first_day']} to {report['last_day']} "
        f"({report['stored_days']} with numbers). Tables in the export: {', '.join(report['tables']) or 'none'}.",
        "",
        f"Baseline: the median of the {p['baseline_days']} days before each morning (at least "
        f"{p['baseline_min_days']} with a value), never the morning itself or a later day. Margins: resting HR "
        f"+{p['rhr_rise_bpm']} bpm, breathing rate +{p['resp_rise_brpm']} a minute, SpO2 -{p['spo2_drop_pts']} points.",
        "",
        f"Labels: {report['labelled_days']} check-in days with a symptoms answer "
        f"({report['labelled_from'] or '-'} to {report['labelled_to'] or '-'}), {report['symptom_days']} of them with "
        f"symptoms. Check-ins are kept {RETENTION_DAYS} days, so most stored days have no label: an alert there is "
        "counted as unlabelled, never as a hit or a false alarm. With this few labels every rate is very uncertain. "
        "`*` marks fewer than 20. Training data only, not medical advice.",
        "",
        "## How often each rule fires",
        "",
        *_rules_md(report),
        "",
        f"## Against the check-ins: either symptom group (lead window {p['lead_days']} days)",
        "",
        *_labels_md(report, "any"),
        "",
        "## Against the check-ins: chest_fever_aches only",
        "",
        *_labels_md(report, "chest_fever_aches"),
        "",
        "## Dates (either symptom group)",
        "",
        *_dates_md(report),
    ]
    return "\n".join(lines)


def _read(path: str) -> Iterable[str]:
    if path == "-":
        return sys.stdin.read().splitlines()
    with open(path, encoding="utf-8") as fh:
        return fh.read().splitlines()


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Replay candidate illness rules over your own stored days (offline).")
    p.add_argument("export", help="the file lab/backtest_export.sql wrote, or - to read it from stdin")
    p.add_argument("--out", required=True, help="a folder outside the repository for illness.md and illness.json")
    p.add_argument("--account", help="the start of the account fingerprint, when the file holds more than one")
    p.add_argument("--rules", help="a JSON file with params and rules to use in place of the defaults")
    args = p.parse_args(argv)
    if bt._inside_repo(args.out):
        print(
            "illness_backtest: --out must be outside the repository, so your data is never committed", file=sys.stderr
        )
        return 2
    try:
        raw = None
        if args.rules:
            with open(args.rules, encoding="utf-8") as fh:
                raw = json.load(fh)
        params, rules = load_rules(raw)
        export = bt.read_export(_read(args.export))
        account = bt.pick_account(export, args.account)
    except (OSError, ValueError) as exc:
        print(f"illness_backtest: cannot run: {exc}", file=sys.stderr)
        return 2
    report = illness_backtest(export, account, params, rules)
    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, "illness.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2, sort_keys=True)
        fh.write("\n")
    with open(os.path.join(args.out, "illness.md"), "w", encoding="utf-8") as fh:
        fh.write(render_md(report))
    fired = sum(r["fire_days"] for r in report["rules"].values())
    print(
        f"illness_backtest: {report['stored_days']} stored days, {report['labelled_days']} labelled, "
        f"{len(report['rules'])} rules, {fired} fire days in all; wrote illness.md and illness.json"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
