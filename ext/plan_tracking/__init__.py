"""Tracking the plan's own sessions against finished activities (PLAN_TRACKING=on, Stage 3).

The plan tracked is the account's active plan (plan_store.tracked_plan); a draft is never tracked, so
without an active plan nothing is stored and the readers answer None. Tracking works on the plan's own
sessions (date, sport, role) without any Garmin write. A Garmin workout id on a
session's row (Stage 2) is only an optional link, through which Garmin's own associatedActivityId wins.

Rules (fixed; docs/training-plan.md "Tracking"):
- Matching is status_common.match_completion_pairs with one day early or late (MAX_EARLY_DAYS,
  MAX_LATE_DAYS) and not_before = the plan's activation (its creation for a row without one), so an activity from before
  the plan never completes one of its sessions. Each activity completes at most one session (an id listed
  twice counts once; a brick's multisport activity its ride and its run); the most sessions are completed
  and, of those ways, the most on their own day.
- On one day the bigger run is offered first (by distance, then time, not by start time), so a warm-up jog
  before a long run does not turn the long run partial; of two sessions on one day the long or quality one
  is offered the run first, and a run too short for it goes to the easy one when it is a full run for that
  (the two swap runs when each is a full run for the other's session).
- v4: a session pairs only with activities of its own sport (session_sport: its "sport", else its key's slot):
  a run, the brick run (-brick) included, with a run; a ride with a ride (indoor and virtual ones too); a swim
  with a pool or open-water swim; a triathlon race with Garmin's multisport activity, and a brick recorded
  as one multisport activity settles the day's -bike and -brick together (_multisport_bricks). A run moves
  to another session of the day only when that session is of its sport. Two sessions on a day are settled each on its
  own, and an activity of the sport of another session planned that day never counts toward `replaced`.
- A matched run under PARTIAL_SHARE (80%) of the planned distance or of the planned time is `partial`;
  otherwise `done` (exactly 80% is done: _under_share compares exactly); a day early or late adds
  `_early` / `_late`.
- A session left without a run is settled only when the data covers its whole window (its early day is in
  the data, its late day too and is over): then it is `replaced` when other sports that day add up to
  REPLACED_SHARE (80%) of its planned time, else `missed`. get_daily_status's two days never settle one;
  get_weekly_status's 14 days do, except from a failed activity search (activities None: nothing) or from
  the days a full page may lack (cut: only from the day after its oldest activity).
- A stored done, partial or replaced link stays as it is when its activity is not in the data being matched
  (a later refresh with fewer days never undoes it) or started before not_before.

The links are written to plan_workouts (plan_store.save_links: a session without a Garmin row gets a
`local` row) by refresh_links(), which get_daily_status calls with yesterday's and today's activities,
get_weekly_status with its 14 days and plan_review_week (Stage 4) with a week's: best effort, it never raises
and logs only a fixed text with the exception's type. It returns the plan state it read and wrote (a
PlanState, or None without a plan), which today_plan(), ours_by_garmin_id(), recent_pain() and week_counts()
take as `state=` so one report reads the plan (and its feedback) once; without it they read the stored links
back themselves. None raises. recent_pain() gives get_daily_status the logged pain behind its pain cap, and
recent_day_pain() (daily status rules v4, 1.2.5) the pain logged by date (log_feedback's date form, any session
that is not a plan session), which needs no plan. week_feedback_by_date() (1.2.5) gives get_weekly_status the
week's effort and pain logged by date; it needs no plan, and no weekly rule reads it. sharp_pain_days() (1.4.6) gives
get_daily_status the dates its symptom_note reads.
Nothing here logs a value from Garmin, the store or the caller.
"""

from __future__ import annotations

import datetime as dt  # noqa: F401 - plan_tracking.dt, as before the split
import hashlib as hashlib
import json as json
import logging as logging
import threading as threading
from typing import Any as Any
from typing import Callable as Callable
from typing import Dict as Dict
from typing import FrozenSet as FrozenSet
from typing import Iterable as Iterable
from typing import List as List
from typing import Mapping as Mapping
from typing import Optional as Optional
from typing import Sequence as Sequence
from typing import Set as Set
from typing import Tuple as Tuple

import plan_sports as plan_sports
import plan_store as ps  # noqa: F401 - plan_tracking.ps, as before the split
import status_common as sc  # noqa: F401 - plan_tracking.sc, as before the split

from plan_tracking.config import (
    _EXPECTED as _EXPECTED,
    _LOCK as _LOCK,
    _soft as _soft,
    _STATE as _STATE,
    account_fp as account_fp,
    configure as configure,
    configured_store as configured_store,
    DONE as DONE,
    FIRST_ROLES as FIRST_ROLES,
    LOG as LOG,
    MAX_EARLY_DAYS as MAX_EARLY_DAYS,
    MAX_LATE_DAYS as MAX_LATE_DAYS,
    MOVED as MOVED,
    PAIN_CAP as PAIN_CAP,
    PARTIAL as PARTIAL,
    PARTIAL_SHARE as PARTIAL_SHARE,
    REPLACED_SHARE as REPLACED_SHARE,
    SETTLED_POSITIVE as SETTLED_POSITIVE,
    SPORT as SPORT,
    SPORTS as SPORTS,
    TRI as TRI,
    TRI_SPORTS as TRI_SPORTS,
    TRI_TYPE_KEYS as TRI_TYPE_KEYS,
    UNTRACKED_ROLES as UNTRACKED_ROLES,
)
from plan_tracking.links import (
    _activity_sport as _activity_sport,
    _hand_to_the_fitting_session as _hand_to_the_fitting_session,
    _int_id as _int_id,
    _multisport_bricks as _multisport_bricks,
    _not_before as _not_before,
    _partial as _partial,
    _parts as _parts,
    _READ as _READ,
    _session_order as _session_order,
    _settles as _settles,
    _shifted as _shifted,
    _size_order as _size_order,
    _start_of as _start_of,
    _today as _today,
    _under_share as _under_share,
    compute_links as compute_links,
    garmin_links as garmin_links,
    normalize_activities as normalize_activities,
    plan_sessions as plan_sessions,
    session_sport as session_sport,
    whole_from as whole_from,
)
from plan_tracking.state import (
    _as_of as _as_of,
    _counts as _counts,
    _done_on as _done_on,
    _feedback_rows as _feedback_rows,
    _hard_left as _hard_left,
    _hard_or_long as _hard_or_long,
    _last_pain as _last_pain,
    _plan_state as _plan_state,
    _race_days as _race_days,
    _session_view as _session_view,
    _sport_order as _sport_order,
    _state as _state,
    _zone_or_utc as _zone_or_utc,
    block_ends as block_ends,
    BLOCK_ENDS_DAYS as BLOCK_ENDS_DAYS,
    BLOCK_ENDS_TEXT as BLOCK_ENDS_TEXT,
    day_sessions as day_sessions,
    feedback_by_date_summary as feedback_by_date_summary,
    main_session as main_session,
    ours_by_garmin_id as ours_by_garmin_id,
    plan_context as plan_context,
    PlanState as PlanState,
    recent_day_pain as recent_day_pain,
    recent_pain as recent_pain,
    refresh_links as refresh_links,
    refresh_plan as refresh_plan,
    sharp_pain_days as sharp_pain_days,
    stored_links as stored_links,
    today_plan as today_plan,
    week_counts as week_counts,
    week_feedback_by_date as week_feedback_by_date,
)
