"""The swim planner's rules: SWIM_RULES (every number of the swim plan) and the sport's constants."""

from __future__ import annotations

from typing import Any, Dict, Mapping

import plan_sports


SPORT = "swim"


SPEC = plan_sports.spec(SPORT)


YARD_M = 0.9144


EPS = 1.0  # metres of rounding slack in the invariants


SWIM_RULES: Dict[str, Any] = {
    "distance_m": [400.0, 10000.0],  # the A race's distance
    "goal_s_per_100m": [50, 300],  # the goal times check_inputs accepts, per 100 m of the race
    "threshold_s_per_100m": [50, 240],  # the swim_threshold input
    "history_weeks": 8,
    "v0_weeks": 4,
    "min_v0_m": 2000.0,
    "start_v0_m": 2000.0,
    "new_step_m": 500.0,
    "peak_ceiling": {"of_max_week": 1.3, "over_v0_m": 6000.0, "of_race": 4.0},
    "long_share": 0.40,
    "long_step_m": 400.0,
    "long_min_m": 1500.0,
    "long_of_race": 1.1,
    "long_max_m": 4200.0,
    "late_long_days": 14,
    "late_long_of_peak": 0.80,
    "last_quality_days_before_race": 2,
    "dose_caps": {"threshold": 0.18, "intervals": 0.10},  # of the week's metres
    "easy_share_min": 0.70,  # of the week's metres
    # each phase's quality kinds (as the run's quality_mix: base, build and peak in turn; taper and race week the
    # first); swim_quality takes the first ones; a deload keeps the first, a B week none
    "quality_mix": {
        "base": [["technique", "threshold"]],
        "build": [["threshold", "intervals"]],
        "peak": [["threshold", "intervals"]],
        "taper": [["threshold_short"]],
        "race": [["intervals_short"]],
    },
    "session_min_m": 1200.0,
    # live test A9: the race week's swims are short openers (at least this, easy reps of 100 when 200s do not fit),
    # placed on the days nearest the race
    "race_week_session_min_m": 800.0,
    "warmup_u": [[2500, 400], [1800, 300], [0, 200]],  # (session at least, warm-up), in pool units
    "cooldown_u": [[1500, 200], [0, 100]],
    "easy": {"reps": [4, 8], "rep_u": 200, "big_rep_u": 400, "small_rep_u": 100, "rest_s": 15},
    "technique": {"drill_u": 50, "drill_reps": [4, 8], "drill_share": 0.4, "rep_u": 100, "reps": [4, 10], "rest_s": 15},
    # min_reps (1.2.0 live test): a week whose dose cap holds fewer than 8 x 100 takes the set down to 6 x 100
    # (a swimmer of 3400-4400 m a week) instead of a technique swim
    "threshold": {"rep_u": 100, "reps": [8, 15], "min_reps": 6, "rest_s": [15, 10], "rest_10_from_reps": 11},
    "intervals": {"rep_u": [100, 50], "reps": [8, 12], "rest_s": 20},
    # pace targets as fractions of the threshold speed; the speeds of steps without a target are for the time
    # estimates only (of the threshold speed, else of the recent mean swim speed: "of_mean")
    "bands_of_threshold": {"threshold": [0.98, 1.02], "intervals": [1.03, 1.08]},
    "speed_of_threshold": {"easy": 0.85, "long": 0.88, "drill": 0.70, "race": 0.95},
    "speed_of_mean": {"easy": 1.0, "long": 1.0, "drill": 0.80, "threshold": 1.08, "intervals": 1.12, "race": 1.05},
    "fallback_speed_mps": 0.70,  # no threshold and no recorded swim speed (2:23/100 m)
    "speed_limits_mps": [0.4, 2.5],
    "estimate": {"min_m": 800.0, "weeks": 8, "fastest": 3, "factor": 0.97, "min_swims": 2},
    "pool_lengths_m": [25.0, 50.0, 22.86],  # 25 m, 50 m, 25 yd
    "max_long_swim_m": [1500.0, 4200.0],  # the max_long_swim_m input
    # rule 12's floors: an easy swim not under this, the week not under min_keep_of_target (acwr) x its target
    "floor_m": 1500.0,
    "rpe": {"easy": "3-4", "technique": "3-4", "long": "4-5", "threshold": "7", "intervals": "8", "race": "9"},
    "feasibility": {
        "min_weeks": 6,
        "min_v0_of_race": 1.0,
        "min_peak_of_race": 2.5,
        "min_long_of_race": 0.8,
        "max_goal_of_threshold": [[1500.0, 1.03], [10000.0, 1.0]],
    },
}


EASY_SWIMS = ("easy", "technique")


QUALITY_SWIMS = ("threshold", "intervals")


TEXT_NO_SWIM_DAY = "no swim day is left once the rest days are taken out"


def swim_rules(rules: Mapping[str, Any]) -> Mapping[str, Any]:
    """The swim rules: rules["by_sport"]["swim"] when the rules carry them, else SWIM_RULES."""
    own = (rules.get("by_sport") or {}).get(SPORT)
    return own if isinstance(own, Mapping) else SWIM_RULES
