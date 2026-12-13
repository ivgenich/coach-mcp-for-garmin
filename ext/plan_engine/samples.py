"""Sample loads and a sample snapshot (plan_engine): the data selfcheck builds its plan from.

Pure and standard library only; plan_engine re-exports every name here.
"""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Mapping, Sequence, Tuple

from plan_engine.rules import Meters, MetersPerSecond, monday, RULES, Seconds
from plan_engine.inputs import ActivityLoad, GarminLoad, Snapshot


def sample_loads(
    today: dt.date,
    week_m: Sequence[float],
    *,
    garmin_gap: float = 0.03,
    run_lpm: float = 1.6,
    bike_min: float = 90.0,
    swim_min: float = 45.0,
    rules: Mapping[str, Any] = RULES,
) -> Tuple[Tuple[ActivityLoad, ...], Tuple[GarminLoad, ...]]:
    """Representative recorded loads for the full weeks before today's (oldest first in week_m): runs on
    Tue, Wed, Thu, Sat and a long run on Sunday (35%) at 3.0 m/s, a ride on Monday and a swim on Friday; and
    Garmin's acute/chronic on the check days, the model's ratio raised by garmin_gap. Test and selfcheck data."""
    acts: List[ActivityLoad] = []
    first = monday(today) - dt.timedelta(days=7 * len(week_m))
    for i, m in enumerate(week_m):
        start = first + dt.timedelta(days=7 * i)
        shares = ((1, 0.1625), (2, 0.1625), (3, 0.1625), (5, 0.1625), (6, 0.35))
        for offset, share in shares:
            meters = Meters(float(m) * share)
            secs = Seconds(meters / 3.0)
            acts.append(
                ActivityLoad(start + dt.timedelta(days=offset), "run", secs, round(secs / 60 * run_lpm, 1), meters)
            )
        if bike_min:
            acts.append(ActivityLoad(start, "bike", Seconds(bike_min * 60), round(bike_min * 1.1, 1)))
        if swim_min:
            acts.append(
                ActivityLoad(start + dt.timedelta(days=4), "swim", Seconds(swim_min * 60), round(swim_min * 0.9, 1))
            )
    daily: Dict[dt.date, float] = {}
    for a in acts:
        daily[a.date] = daily.get(a.date, 0.0) + a.load
    garmin = []
    for back in rules["acwr"]["check_days_ago"]:
        day = today - dt.timedelta(days=int(back))
        acute = sum(daily.get(day - dt.timedelta(days=k), 0.0) for k in range(7))
        chronic = sum(daily.get(day - dt.timedelta(days=k), 0.0) for k in range(28)) / 4
        if chronic > 0:
            garmin.append(GarminLoad(day, round(acute + garmin_gap * chronic, 1), round(chronic, 1)))
    return tuple(acts), tuple(garmin)


def sample_snapshot(today: dt.date = dt.date(2027, 11, 24)) -> Snapshot:
    weeks = tuple(Meters(m) for m in (36000.0, 41000.0, 38000.0, 44000.0, 39000.0, 42000.0, 37000.0, 42000.0))
    acts, garmin = sample_loads(today, weeks)
    return Snapshot(
        today=today,
        week_m=weeks,
        week_runs=(4, 5, 4, 5, 4, 5, 4, 5),
        longest_run_8w_m=Meters(19600.0),
        lt_speed_mps=MetersPerSecond(3.55),
        prediction_s=(("marathon", 3 * 3600 + 57 * 60), ("half", 3600 + 53 * 60)),
        activity_load=acts,
        garmin_load=garmin,
    )
