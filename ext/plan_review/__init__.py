"""The weekly plan review (Stage 4, review rules v2): proposals that only hold or reduce load.

Pure and standard library only, like plan_engine: review_week() takes one reviewed week of a stored plan (its
sessions, the tracked links, the athlete's RPE and pain, the linked runs' distance and speed) and the week's
health numbers (weekly_status' flags, the short nights, HRV, Garmin's ACWR, today's daily level and caps) and returns
the metrics and the proposed changes. Each change has a change_id, its rule (A1-A8), a kind, from and to, a
one-sentence reason that cites its number, evidence {metric, value, threshold}, and the edits it stands for in
machine form. docs/training-plan.md "Plan review rules v2" says the rules in words; REVIEW_RULES holds every
number and is echoed in plan_review_week's answer.

A change never raises load: every proposal targets the week after the reviewed one (or today, A8) and is
proposed only when its value is below the plan's (A6's advice is a change of its own when nothing is left to
hold or drop). apply_changes() patches the stored version the athlete reviewed: every stored session stays as
it is, and only the sessions after today a change targets are shortened, dropped or eased (today's only for
A8), at the bands the stored plan already uses; a shortened long session is the next normal week's step
reference, so the later long sessions the step then holds lower are shortened too, and the version records every
week each change altered (review "weeks"). The patch is checked again: rule_problems() (the plan rules a
shortening can break, by the planners' own checks on the stored sessions, week by week) and no_raise() against
the stored plan refuse a change, with the rule that blocks it.
The patched version's plan_basis counts each cut week at its cut size and keeps a cap with its week
(_review_basis), so a later rebuild of the plan keeps the cut and grows the weeks after it from it.

The rules (REVIEW_RULES; one week Monday to Sunday, "next week" the week after it):
  A1 completion of the week's due km (runs linked done or partial, each counted up to its planned km, over the
     planned km of the sessions already settled) under 70% -> next week repeats this week's planned km;
  A2 HRV down or 3 or more short nights (weekly_status.evaluate_flags) -> next week becomes a deload
     (0.78 x this week's planned km); Garmin's ACWR above 1.3 counts only together with another signal (the
     week's mean easy RPE of 6 or more), never alone;
  A3 the week's long run missed -> next week's long run at most the missed length (the plan's cap and its
     2 km step still hold: the run only gets shorter);
  A4 mean easy-run RPE of 6 or more in this week and the week before -> the easy and long bands 3% slower
     (only in a plan of runs only, runs_only: easy_band_slowdown is a running plan's input), and next week's
     km 10% lower;
  A5 a quality session run at 2% or more above its planned average speed with RPE 5 or less -> suggest a
     threshold retest (advice: changes no session);
  A6 pain of 4 or more, or sharp pain, in the week -> next week holds this week's km and its quality sessions
     become easy runs, with the fixed text "see a physiotherapist or doctor" (only that advice when there is
     nothing to hold or drop);
  A7 a missed week (no due km done) -> next week at most 1.10 x the km of the last week that was done;
  A8 today's daily level red, or a daily cap of rest or no_hard (daily_status' caps; v2), while the plan has a
     quality session today -> that session becomes an easy run of the same distance; with such a cap a long run
     today too becomes an easy run, of at most the plan's easy-run length (v2, owner's decision Q4). A shorten cap
     never triggers A8, and a session already done or partly done today stays. v2 changed every change_id (the id
     hashes the rules version); an A8 id hashes its day too.

v4 step E (the block at the end): the same rules for rides (minutes) and swims (metres), review_plan() for every
sport a plan schedules (a run-only plan: review_week's answer unchanged), and the ride and swim edits.
"""

from __future__ import annotations

import dataclasses as dataclasses
import datetime as dt  # noqa: F401 - plan_review.dt, as before the split
import hashlib as hashlib
from typing import Any as Any
from typing import Dict as Dict
from typing import Iterable as Iterable
from typing import List as List
from typing import Mapping as Mapping
from typing import NewType as NewType
from typing import Optional as Optional
from typing import Sequence as Sequence
from typing import Set as Set
from typing import Tuple as Tuple

import plan_engine as pe  # noqa: F401 - plan_review.pe, as before the split
import plan_fitness as plan_fitness
import plan_sport_overrides as pso  # noqa: F401 - plan_review.pso, as before the split
import plan_sports as plan_sports

from plan_review.rules import (
    ADVICE_PAIN as ADVICE_PAIN,
    ADVICE_RETEST as ADVICE_RETEST,
    ADVICE_RETEST_SPORT as ADVICE_RETEST_SPORT,
    CAP_WORDS as CAP_WORDS,
    DONE as DONE,
    EASY_ROLES as EASY_ROLES,
    EPS_KM as EPS_KM,
    Km as Km,
    MAX_EASY_BAND_SLOWDOWN as MAX_EASY_BAND_SLOWDOWN,
    PARTIAL as PARTIAL,
    Pct as Pct,
    REVIEW_RULES as REVIEW_RULES,
    REVIEW_RULES_VERSION as REVIEW_RULES_VERSION,
    SPORT_EASY as SPORT_EASY,
    SPORT_EPS as SPORT_EPS,
    SPORT_FIELD as SPORT_FIELD,
    SPORT_NOUN as SPORT_NOUN,
    SPORT_ORDER as SPORT_ORDER,
    SPORT_QUALITY as SPORT_QUALITY,
    SPORT_UNITS as SPORT_UNITS,
)
from plan_review.sessions import (
    _act_amount as _act_amount,
    _bands as _bands,
    _done_amount as _done_amount,
    _floor_m as _floor_m,
    _fmt_u as _fmt_u,
    _in_week as _in_week,
    _km as _km,
    _mean as _mean,
    _round_u as _round_u,
    _run_km as _run_km,
    _runs as _runs,
    _speed as _speed,
    _StoredPaces as _StoredPaces,
    _week_of as _week_of,
    _weeks as _weeks,
    a8_cap as a8_cap,
    amount_of as amount_of,
    change_id as change_id,
    done_km as done_km,
    done_sport as done_sport,
    Feedback as Feedback,
    Health as Health,
    plan_sports_of as plan_sports_of,
    Run as Run,
    runs_only as runs_only,
    Session as Session,
    session_sport as session_sport,
    sessions_of as sessions_of,
    sport_sessions_of as sport_sessions_of,
    SportSession as SportSession,
)
from plan_review.run_rules import (
    _a2_signal as _a2_signal,
    _a8_changes as _a8_changes,
    _a8_trigger as _a8_trigger,
    _cap_why as _cap_why,
    _change as _change,
    _easy_long_m as _easy_long_m,
    _fmt as _fmt,
    _health_metrics as _health_metrics,
    _pain_evidence as _pain_evidence,
    CAP_THRESHOLD as CAP_THRESHOLD,
    review_week as review_week,
    week_facts as week_facts,
    WeekFacts as WeekFacts,
)
from plan_review.sport_rules import (
    _ftp_of as _ftp_of,
    _planned_power_pct as _planned_power_pct,
    _planned_swim_speed as _planned_swim_speed,
    _quality_ratio as _quality_ratio,
    _sport_a8 as _sport_a8,
    _steps_time as _steps_time,
    a8_swappable as a8_swappable,
    a8_today as a8_today,
    quality_today as quality_today,
    review_plan as review_plan,
    review_sport_week as review_sport_week,
    sport_week_facts as sport_week_facts,
    SportWeekFacts as SportWeekFacts,
)
from plan_review.run_edits import (
    _cap_run as _cap_run,
    _cap_week as _cap_week,
    _keep_long_steps as _keep_long_steps,
    _long_time_cap as _long_time_cap,
    _make_easy as _make_easy,
    _Refused as _Refused,
    _remake as _remake,
    _slow_down as _slow_down,
    _totals as _totals,
    _week_for as _week_for,
    inputs_from_echo as inputs_from_echo,
    overrides_from_echo as overrides_from_echo,
    stored_inputs as stored_inputs,
)
from plan_review.sport_edits import (
    _apply_sport_edit as _apply_sport_edit,
    _Remaker as _Remaker,
    _sport_cap_week as _sport_cap_week,
    _sport_easy as _sport_easy,
    _sport_long_steps as _sport_long_steps,
    _sport_sessions as _sport_sessions,
    _sport_totals as _sport_totals,
    sport_cap_key as sport_cap_key,
    sport_steps as sport_steps,
)
from plan_review.apply import (
    _apply_edit as _apply_edit,
    _by_date as _by_date,
    _hard_days as _hard_days,
    _joined as _joined,
    _later_keys as _later_keys,
    _review_basis as _review_basis,
    _review_basis_sport as _review_basis_sport,
    all_patch_problems as all_patch_problems,
    applied_weeks as applied_weeks,
    apply_changes as apply_changes,
    for_day as for_day,
    changed_weeks as changed_weeks,
    no_raise as no_raise,
    no_raise_all as no_raise_all,
    patch_problems as patch_problems,
    ProblemKey as ProblemKey,
    rule_problems as rule_problems,
    RUN_RULES as RUN_RULES,
    sport_no_raise as sport_no_raise,
    sport_patch_problems as sport_patch_problems,
)
