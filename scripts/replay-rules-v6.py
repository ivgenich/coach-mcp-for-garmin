#!/usr/bin/env python3
"""Counts how often daily rules v6 would have carried a cap over your stored check-ins, before you turn it on.

    python3 scripts/replay-rules-v6.py checkins.json
    python3 scripts/replay-rules-v6.py - < checkins.json
    python3 scripts/replay-rules-v6.py checkins.json --until 2027-03-10

The input is the answer of get_checkins (ask Claude for the check-ins of the last 90 days and save the JSON it got),
read from a file or, with -, from standard input. Nothing is sent, stored or changed. The output is counts only: no
date, no symptom, no pain value and no location, so it can be shown to somebody else.

It replays every day from the first check-in to the last one (or --until) with the server's own rule
(checkin.carried_caps). It does not know a day's level, its planned session or the pain logged with log_feedback, so
"stricter than version 5's caps" is the most days the advice could have differed, not how many did: the server's
"rules v6 shadow" log lines count those (docs/daily-status.md). Under MIN_DAYS days it says the count is too small to
decide on. Exit codes: 0 counted, 2 the input cannot be read. Standard library only.
"""

import argparse
import datetime
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ext"))
import checkin

MIN_DAYS = 20
MAX_DAYS = 400  # check-ins are kept 90 days: a longer span is a wrong date
STRICT = {"shorten": 1, "no_hard": 2, "rest": 3}
BAD_INPUT = 'replay: the input is not an answer of get_checkins (JSON with a "checkins" list)'


class BadInput(ValueError):
    """str() is a fixed text without a value of the input."""


def records(text):
    """{date: record} from get_checkins' answer; each record is checked as the server checks it."""
    try:
        rows = json.loads(text)["checkins"]
        out = {}
        for row in rows:
            out[datetime.date.fromisoformat(row["date"])] = dict(checkin.check_record(row), date=row["date"])
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):  # CheckinError is a ValueError
        raise BadInput(BAD_INPUT) from None
    return out


def replay(rows, until=None):
    """The counts over every day from the first check-in to `until` (default: the last check-in)."""
    counts = dict.fromkeys(("days", "with_checkin", "own_cap", "carried", "carried_no_checkin", "stricter", "run"), 0)
    if not rows:
        return counts
    first, last = min(rows), until or max(rows)
    if not 0 <= (last - first).days < MAX_DAYS:
        raise BadInput("replay: the dates span no time or more than %d days" % MAX_DAYS)
    earlier, run = list(rows.values()), 0
    for n in range((last - first).days + 1):
        day = first + datetime.timedelta(days=n)
        own = checkin.record_caps(rows.get(day))
        carried = [item["cap"] for item in checkin.carried_caps(day, rows.get(day), earlier)]
        counts["days"] += 1
        counts["with_checkin"] += day in rows
        counts["own_cap"] += bool(own)
        counts["carried"] += bool(carried)
        counts["carried_no_checkin"] += bool(carried) and day not in rows
        counts["stricter"] += max(map(STRICT.get, carried), default=0) > max(map(STRICT.get, own), default=0)
        run = run + 1 if carried else 0
        counts["run"] = max(counts["run"], run)
    return counts


def report(counts):
    lines = [
        "days replayed: %(days)d, with a check-in: %(with_checkin)d",
        "days version 5 caps from the day's own check-in: %(own_cap)d",
        "days version 6 carries a cap over: %(carried)d (without a check-in that day: %(carried_no_checkin)d)",
        "days that carried cap is stricter than version 5's caps: %(stricter)d",
        "longest run of days with a carried cap: %(run)d",
    ]
    if counts["days"] < MIN_DAYS:
        lines.append("too few: %%(days)d days are under %d; do not decide on these counts" % MIN_DAYS)
    return "\n".join(line % counts for line in lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Counts how often daily rules v6 would carry a check-in's cap over.")
    parser.add_argument("file", help="get_checkins' answer as JSON, or - for standard input")
    parser.add_argument("--until", type=datetime.date.fromisoformat, help="the last day to replay, YYYY-MM-DD")
    args = parser.parse_args(argv)
    try:
        if args.file == "-":
            text = sys.stdin.read()
        else:
            with open(args.file, encoding="utf-8") as f:
                text = f.read()
        print(report(replay(records(text), args.until)))
    except BadInput as exc:
        print(exc, file=sys.stderr)
        return 2
    except (OSError, UnicodeDecodeError) as exc:
        print("replay: the file cannot be read (%s)" % type(exc).__name__, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
