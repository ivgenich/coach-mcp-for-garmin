"""analyze_activity: one activity's intervals, sets and swim lengths, computed on the server.

"How was today's swim?" or "did I hit my intervals?" would otherwise send a chat model through a large splits
answer, where it counts lengths and averages laps itself. This tool does that arithmetic with fixed rules
(ANALYSIS_RULES_VERSION) and answers small: the model only explains. Read-only: Garmin reads only, and the daily
rules are untouched. Stateless by default: the database is read only with ACTIVITY_FEEDBACK=on and written only
with ANALYSIS_STORE=on (both below).

Garmin calls (each through status_common.fetch_all, under launch.py's call guard): the activity first, alone, so
a login or rate-limit failure stops there; then in parallel the laps (full mode: Garmin's splits; key mode: the
activity's own FIT file, analyze_fit), the calendar of the activity's day (full mode), the sport's threshold, and
the context (at most 3 calls: last night's sleep, readiness in full mode, the day before's activities); last the
planned workout's steps, when the calendar links one.

Rules (fixed; every value used is in "thresholds_used", a value Garmin did not give is null and listed in
"missing" with its reason, never estimated):

Workout link. The calendar entry of the activity's local day whose associatedActivityId is this activity; else
the one entry of the same sport that day with no activity linked (two or more: no link, listed). Laps meet steps
by the step number Garmin puts on each lap (wktStepIndex; daily_status.step_index_maps, the ordering that places
more laps), else by order when the laps and the steps run in step (Zwift writes one lap per block): as many laps
as steps run (a last lap under step_order_tail_lap_max_s may be extra), and at least step_order_min_share of the
timed or measured steps within step_order_tolerance_pct (or step_order_tolerance_s) of their lap. In key mode the
FIT file's own workout steps, by the lap's step number.

Intervals (runs, rides and other sports). A rep is a lap whose step is not a warm-up, cool-down, recovery or rest.
Its target is the step's own range (daily_status.step_ranges, primary target first): watts (a % FTP range times
the FTP), speed for pace, bpm for heart rate; a zone number or a % max HR range is no target here. Actual: the
lap's average power, moving speed or heart rate, as the target. pct = actual / target midpoint x 100 (whole); band:
in_range inside Garmin's own range, near outside by at most band_near_pct of the midpoint, else off. Avg and max
HR per rep. Without a link: laps of at least min_lap_s split into work and easy by the lap metric (power on a ride
with power, else speed) at the largest gap between two groups (Otsu), only when the work group's mean is at least
unlinked_split_ratio times the easy group's; else every lap is work. Every rep of an unlinked activity has a null
target (never invented) and its set gets no pct or band. Nor does a ride whose laps, hard and easy alike, are all at
about the same share of their power targets, far from 100% (scaled_share): workout.power_share_pct and the flag
targets_scaled_suspected say so.

A multisport activity (a triathlon, a brick recorded as one) gets no reps or sets: its laps are its legs. The answer
lists the legs Garmin names, each with its own activity id, to be analysed one by one (legs.py).

Sets. Consecutive reps (easy laps between them allowed) with the same target and a duration or distance within
similar_rep_pct of the first rep's (a ride: duration only) form a set (2 reps or more). Per set: mean, spread (max - min), fade = first
minus last as a percent of the first (positive: the last rep was lower in power or slower) and HR drift = last
rep's avg HR minus the first's.

Swims (pool). Each length is rest (no distance: an idle length), drill (Garmin's stroke type is drill: the
athlete's Drill Log; never inferred), or else normal or fins_suspected. Per stroke, the reference is the median
speed and median strokes of its active, non-drill lengths with more than kick_strokes_max strokes, when there are
at least median_min_lengths of them (else no fins check for that stroke, listed). A length is
length_error_suspected (Garmin missed or added a turn) at length_error_fast_ratio x the median speed or more, or
at length_error_slow_ratio or less with length_error_strokes_ratio x the median strokes or more; kick_suspected
with kick_strokes_max strokes or fewer. Both stay "normal" but count in no statistic. fins_suspected: speed at
least fins_speed_ratio x the median AND strokes at most fins_strokes_ratio x the median; in a set (a run of laps
of one distance, rests under swim_set_rest_max_s) that holds fins_set_min_strict such lengths, also a length
passing the speed test with strokes at most fins_set_strokes_ratio x the median. Always "suspected": a guess
from speed and strokes. Normal lengths only: median time and strokes per 25 m (the pool length normalised:
x 25 / pool metres, 25 yd pools too), SWOLF per 25 m (time + strokes), the best 25, 50 and 100 m from
consecutive normal lengths of one lap (scaled to the distance when the pool does not divide it). A swim's HR
from the wrist (no strap in the FIT file; not known in full mode, so assumed) carries the flag
wrist_hr_in_water_low_confidence.

Thresholds. A ride: Garmin's cycling FTP; a run: Garmin's lactate threshold pace and HR; a pool swim: the swim
threshold pace plan_swim.estimate_threshold gives from the pool swims of the 8 weeks to the activity (that
estimate uses whole-swim pace, so lengths with fins count in it). Each with its date and source.

Context. Last night's sleep (the night filed under the activity's day), the morning's readiness (full mode), and
the day before's activities and load.

concise: totals, set rows (at most concise_sets_max), the blocks, flags and missing, about 1,500 tokens at most.
detailed adds every rep, or every length of a swim (at most detailed_rows_max rows, then the fins_suspected
lengths past them). Every length row and swim.fins_suspected entry carries n, the length's number in the swim (1
= the first, rest lengths counted): log_feedback's lengths_override "length". A set gives first_lap and
last_lap. The pool length is in metres in both modes; in a yard pool (YARD_POOLS_M) a swim set's rep is named in
yards.

Names, notes and descriptions typed in Garmin never reach the answer; only numbers, type keys and dates do.

How it felt (ACTIVITY_FEEDBACK=on, full mode, only when log_feedback holds a record for this activity; with the
switch off or no record the answer is byte for byte the one above). The athlete's lengths_override wins per
length (its "length" is the length number n: 1 = the first length, rest lengths counted); a length with no
distance takes only "rest". The rules run first, then the declared classes replace theirs. Equipment with fins
turns every fins_suspected length into a declared "fins" length; equipment logged without fins turns them into
normal lengths; an equipment list given empty ([]) declares no equipment and turns them into normal lengths too
(note "Declared: no equipment"); equipment never given (None) declares nothing. The normal-length statistics then
use these classes.
The answer gains a "feedback" block: rpe, sRPE, equipment, the athlete's usual rpe (the median of their earlier
records of the same sport and intensity band, at most felt_harder_records_max of the felt_harder_days days before
the activity's day, this activity left out) and felt_harder_than_usual: true when there are at least
felt_harder_min_records of them and rpe >= that median + felt_harder_rpe_over_median. A wellness note for the
athlete; it feeds no other rule and never get_daily_status.

Stored analyses (ANALYSIS_STORE=on): this module wires itself into analysis_store at import (set_analyzer):
analyze_for_store() is the worker's analysis, extract_from() the compact numeric extract and derive() the stored
answer from an extract alone (stored_view(): the parts an extract holds, cleaned to numbers and code words). The
tool stores derive(extract) after it built its answer (analysis_tools.after_analysis); the answer never changes.
trend_numbers() gives get_metric_trend's swim and set numbers by these same rules.
"""

from __future__ import annotations

import math
from typing import Any, Callable, Dict

import analysis_store
import mcp2_compat
import status_common as sc

from analyze_activity.rules import (
    LEGS_MAX as LEGS_MAX,
    MOVED_EARLY_DAYS as MOVED_EARLY_DAYS,
    MOVED_LATE_DAYS as MOVED_LATE_DAYS,
    _DATE_RE as _DATE_RE,
    _EASY as _EASY,
    _FIT_SLOTS as _FIT_SLOTS,
    _GARMIN_EASY_INTENSITY as _GARMIN_EASY_INTENSITY,
    _RULES_FEEL as _RULES_FEEL,
    _RULES_INTERVALS as _RULES_INTERVALS,
    _RULES_STEP_ORDER as _RULES_STEP_ORDER,
    _RULES_SWIM as _RULES_SWIM,
    _STROKES as _STROKES,
    _TYPE_KEY_RE as _TYPE_KEY_RE,
    ANALYSIS_RULES_VERSION as ANALYSIS_RULES_VERSION,
    BEST_DISTANCES_M as BEST_DISTANCES_M,
    CALL_TIMEOUT_S as CALL_TIMEOUT_S,
    CHARS_PER_TOKEN as CHARS_PER_TOKEN,
    CONCISE_MAX_TOKENS as CONCISE_MAX_TOKENS,
    DEADLINE_S as DEADLINE_S,
    FINS_LISTED as FINS_LISTED,
    FIT_BUSY_DEFER_S as FIT_BUSY_DEFER_S,
    FIT_BUSY_GROUP as FIT_BUSY_GROUP,
    FIT_BUSY_TEXT as FIT_BUSY_TEXT,
    FIT_PARSE_S as FIT_PARSE_S,
    FIT_PARSES_MAX as FIT_PARSES_MAX,
    FIT_SLOT_POLL_S as FIT_SLOT_POLL_S,
    FIT_SLOT_WAIT_S as FIT_SLOT_WAIT_S,
    FORMATS as FORMATS,
    LOG as LOG,
    Missing as Missing,
    NO_ACTIVITY_TEXT as NO_ACTIVITY_TEXT,
    RULES as RULES,
    SWIM_HISTORY_WEEKS as SWIM_HISTORY_WEEKS,
    TREND_SWIM_EFFORTS_M as TREND_SWIM_EFFORTS_M,
)
from analyze_activity.laps import (
    _agrees as _agrees,
    _bad as _bad,
    _date10 as _date10,
    _length_from_splits as _length_from_splits,
    _load as _load,
    _miss as _miss,
    _nonneg as _nonneg,
    _pace as _pace,
    _pos as _pos,
    _r as _r,
    activity_facts as activity_facts,
    lap_gaps as lap_gaps,
    laps_from_splits as laps_from_splits,
    match_steps as match_steps,
)
from analyze_activity.reps import (
    _group_sets as _group_sets,
    _laps_text as _laps_text,
    _metric_of as _metric_of,
    _otsu_split as _otsu_split,
    _rep_label as _rep_label,
    _rep_row as _rep_row,
    _same_shape as _same_shape,
    _set_rows as _set_rows,
    _show as _show,
    _similar as _similar,
    _unlinked_kind as _unlinked_kind,
    band as band,
    intervals as intervals,
    scaled_share as scaled_share,
    rep_target as rep_target,
    unit_of as unit_of,
    work_laps as work_laps,
)
from analyze_activity.swim import (
    _best as _best,
    _DECLARED as _DECLARED,
    _per25 as _per25,
    _pool_m as _pool_m,
    _rep_distance as _rep_distance,
    _speed as _speed,
    apply_feedback as apply_feedback,
    best_normal_s as best_normal_s,
    classify_lengths as classify_lengths,
    normal_stats as normal_stats,
    pool_unit as pool_unit,
    swim_block as swim_block,
    swim_set_rows as swim_set_rows,
    swim_sets as swim_sets,
    YARD_M as YARD_M,
    YARD_POOLS_M as YARD_POOLS_M,
)
from analyze_activity.legs import (
    is_multisport as is_multisport,
    leg_ids as leg_ids,
)
from analyze_activity.answer import (
    _clean_rep as _clean_rep,
    _interval_part as _interval_part,
    _swim_part as _swim_part,
    analysis_from as analysis_from,
    context_block as context_block,
    feel_block as feel_block,
    swim_estimate as swim_estimate,
    thresholds_block as thresholds_block,
)
from analyze_activity.stored import (
    _EASY_KIND as _EASY_KIND,
    _intensity_kind as _intensity_kind,
    _INTENSITY_KINDS as _INTENSITY_KINDS,
    _length_input_cls as _length_input_cls,
    _one_work_step as _one_work_step,
    _SPORT_TYPE as _SPORT_TYPE,
    _swim_feedback as _swim_feedback,
    derive as derive,
    extract_from as extract_from,
    inputs_from_extract as inputs_from_extract,
    STORED_FLAGS as STORED_FLAGS,
    STORED_TOTALS as STORED_TOTALS,
    stored_view as stored_view,
    trend_numbers as trend_numbers,
)
from analyze_activity.fetch import (
    _workout_name as _workout_name,
    _calls as _calls,
    _curate as _curate,
    _failed as _failed,
    _feedback_inputs as _feedback_inputs,
    _fit_slot as _fit_slot,
    _lap_inputs as _lap_inputs,
    _link_entry as _link_entry,
    _parse_fit as _parse_fit,
    _read_fit as _read_fit,
    _recorder as _recorder,
    _run as _run,
    _source_failed as _source_failed,
    _why as _why,
    _worker_key_mode as _worker_key_mode,
    _workout_inputs as _workout_inputs,
    analyze_for_store as analyze_for_store,
    build_analysis as build_analysis,
    build_inputs as build_inputs,
    FitBusy as FitBusy,
    keep_copy as keep_copy,
    store_analysis as store_analysis,
)


def _wire_store() -> None:
    """Give analysis_store this module's analyzer (its worker and its re-derivation use it)."""
    analysis_store.set_analyzer(
        analysis_store.Analyzer(rules_version=str(ANALYSIS_RULES_VERSION), analyze=analyze_for_store, derive=derive),
        replace=False,
    )


_wire_store()


def approx_tokens(text: str) -> int:
    return int(math.ceil(len(text) / CHARS_PER_TOKEN))


# --- MCP tool -----------------------------------------------------------------------------------------------------


def register_tools(app: Any, get_client: Callable[[], Any], key_mode: bool = False) -> Any:
    """Register analyze_activity on upstream's (filtered) app. Key mode reads the activity's FIT file instead
    of Garmin's splits."""

    @app.tool()
    @mcp2_compat.server_loop
    async def analyze_activity(activity_id: str, response_format: str = "concise") -> str:
        """One activity's intervals, sets and swim lengths, computed on the server: use it for "how was my
        swim/ride/run?" or "did I hit my intervals?" instead of reading splits. One at a time:
        for several, get_activities and one compare_periods are enough.

        Reps against the planned workout's own targets (% of the target's middle, in range / near / off), sets (mean,
        spread, fade, HR drift); for a pool swim, lengths classed normal, drill, rest or fins_suspected (the server's
        guess from speed and strokes: say fins may have been used), with times, strokes and SWOLF per 25 m. Also the
        threshold used and the context Garmin shares (last night's sleep, readiness, the day before's activities).
        With the athlete's log_feedback record for it, a "feedback" block: rpe, sRPE and felt_harder_than_usual
        (harder than their usual for such sessions; an effort note only). Explain its numbers; never recompute them. A
        value in "missing" is missing: say so. Unlinked, a run or ride set of nearly all laps is likely auto-laps, not
        intervals.

        A set's pct is its mean as a % of the middle of the target range (100 = the middle), not a distance from
        the range; fade_pct is the first rep minus the last, in % of the first (positive: the last was lower or
        slower); hr_drift is the last minus the first. A swim set has seconds only: spread_s, and fade_s, the last
        minus the first (positive: slower). first_lap and last_lap are lap numbers. A swim length's number is its
        n (each "lengths" row with detailed, and swim.fins_suspected), rest lengths counted: quote n as given and
        never count lengths yourself. Give these as returned; add no percentage of your own.

        Args:
            activity_id: Garmin activity id (from get_activities or get_activities_by_date).
            response_format: concise (sets and totals) or detailed (adds every rep or length, with its n).
        """
        try:
            inputs, fmt = await build_inputs(get_client(), activity_id, response_format, key_mode=key_mode)
        except (sc.BadArgument, sc.SystemicFailure) as exc:
            return f"Error: {exc}"
        except sc.NoData:
            return NO_ACTIVITY_TEXT
        sink: Dict[str, Any] = {}
        result = analysis_from(inputs, fmt, sink)
        await store_analysis(inputs, sink)
        await keep_copy(inputs)
        return sc.compact_json(result)

    return app
