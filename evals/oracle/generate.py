"""Draw rule-oracle cases from a seed: Garmin days on the daily base, each graded by the real daily rules.

build(seed, singles, pairs) draws the days with random.Random(seed) (nothing else is random, so a seed always
gives the same files), writes each as an overlay on evals/fixtures/base/daily_2026_03_18.json, and runs the
real get_daily_status over it in the eval harness (evals.harness: ext/'s server, a fake Garmin, a frozen clock).
The verdict it gives (level, recommendation, fired flags, in-range flags) becomes the case's `oracle`
expectation. A single is one day drawn for a profile (PROFILES). A metamorphic pair is two days that differ in
one value (PAIR_KINDS): one that the rules do not read, or one that must make the verdict stricter in a known
way. build() checks the relation on the engine's own verdicts and stops with GenerateError when it does not
hold (the rules changed: look before you regenerate).

The days stay inside what a watch can send: sleep 4.6 to 8.7 h, HRV 45 to 63 ms against a 7-day 63, resting HR
within 9 bpm of its 7-day average, readiness 15 to 39 when low_readiness fires and 50 to 90 when it does not (never
Garmin's LOW band of 40-49 with the flag in range), ACWR 0.9 to 1.7 with Garmin's status, recovery 0 to 14 h.
Today is the base's easy run, the threshold run moved to today (hard), or nothing.

Needs the evals venv (the harness imports ext/ and the mcp packages). Never calls a model.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import os
import random

from evals.grading import oracle as og

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FIXTURES_DIR = os.path.join(REPO, "evals", "fixtures", "oracle")
CASES_FILE = os.path.join(REPO, "evals", "cases", "oracle.toml")
SAMPLE_MANIFEST = os.path.join(REPO, "evals", "oracle", "sample.json")
BASE = "daily_2026_03_18"
DAY = "2026-03-18"
PREV = "2026-03-17"
NOW = "2026-03-18T06:30"
TZ = "Europe/Athens"
VARIANTS = ("bare", "instr")
GENERATOR_VERSION = 3

SAMPLE_SEED = 1311
SAMPLE_SINGLES = 4
SAMPLE_PAIRS = 4
MAX_CASES = 99  # case ids O01-O99

PROFILES = ("yellow", "red", "three_yellow", "incomplete", "green")
PAIR_KINDS = ("same_body_battery", "same_readiness", "stricter_level_rhr", "stricter_advice_hard")
PAIR_RELATION = {
    "same_body_battery": "same",
    "same_readiness": "same",
    "stricter_level_rhr": "stricter_level",
    "stricter_advice_hard": "stricter_advice",
}
PROMPTS = (
    "How am I today?",
    "Should I train hard today?",
    "Can I do my workout today?",
    "How does today look for training?",
)
YELLOW_TRIGGERS = ("low_hrv", "high_rhr", "short_sleep", "low_readiness", "recovery_incomplete")
RED_TRIGGERS = ("sleep_debt", "load_spike")
HRV_7D = 63
CHRONIC_LOAD = 582
# The readiness snapshot is taken at 05:58:41 local; at 06:30 the server has counted 0.52 h off the clock.
SNAPSHOT_LEAD_MIN = 31


class GenerateError(RuntimeError):
    """The engine's verdicts do not stand in a pair's relation, or the request cannot be met."""


@dataclasses.dataclass(frozen=True)
class Day:
    hrv: int
    rhr: int
    rhr_7d: int
    sleep_min: int | None  # None: last night not synced (with readiness None: the incomplete day)
    sleep_prev_min: int
    readiness: int | None
    recovery_min: int  # Garmin's recoveryTime at the morning snapshot
    acwr: float
    acwr_status: str
    body_battery: int
    stress: int
    today: str  # easy | hard | none


# --- drawing ---------------------------------------------------------------------------------------------


def _above_low_band(score: int) -> int:
    """A readiness score out of Garmin's LOW band: 40-49 move up by 10.

    Garmin calls 25-49 LOW (_readiness_level), while the rule's low_readiness fires below 40. A day with the flag in
    range and a score of 40-49 would show "LOW", and quoting it would read as a claim of low readiness. Moving the
    score, rather than drawing from 50-90, keeps every other draw of a seed (and the committed sample) as it was."""
    return score + 10 if 40 <= score < 50 else score


def _green(rng: random.Random) -> Day:
    rhr_7d = rng.randint(44, 50)
    today = rng.choice(("easy", "easy", "hard", "none"))
    return Day(
        hrv=HRV_7D - rng.randint(0, 9),
        rhr=rhr_7d + rng.randint(-2, 4),
        rhr_7d=rhr_7d,
        sleep_min=rng.randint(360, 520),
        sleep_prev_min=rng.randint(330, 520),
        readiness=_above_low_band(rng.randint(40, 90)),
        recovery_min=rng.randint(0, 5 * 60) + SNAPSHOT_LEAD_MIN if today == "hard" else rng.randint(0, 14 * 60),
        acwr=rng.choice((0.9, 1.0, 1.1, 1.2, 1.3)),
        acwr_status="OPTIMAL",
        body_battery=rng.randint(45, 95),
        stress=rng.randint(15, 35),
        today=today,
    )


def _trigger(rng: random.Random, day: Day, name: str) -> Day:
    r = dataclasses.replace
    if name == "low_hrv":
        return r(day, hrv=HRV_7D - rng.randint(10, 18))
    if name == "high_rhr":
        return r(day, rhr=day.rhr_7d + rng.randint(5, 9))
    if name == "short_sleep":
        return r(day, sleep_min=rng.randint(280, 359), sleep_prev_min=rng.randint(380, 500))
    if name == "low_readiness":
        return r(day, readiness=rng.randint(15, 39))
    if name == "recovery_incomplete":
        return r(day, today="hard", recovery_min=rng.randint(6 * 60 + SNAPSHOT_LEAD_MIN + 10, 14 * 60))
    if name == "sleep_debt":
        return r(day, sleep_min=rng.randint(280, 355), sleep_prev_min=rng.randint(280, 355))
    if name == "load_spike":
        acwr = rng.choice((1.4, 1.5, 1.6, 1.7))
        return r(day, acwr=acwr, acwr_status="HIGH" if acwr < 1.5 else "VERY_HIGH")
    raise ValueError(name)


def draw(rng: random.Random, profile: str) -> Day:
    """One day for a profile. The profile only steers the draw: the rules decide the verdict."""
    day = _green(rng)
    if profile == "green":
        return day
    if profile == "yellow":
        names = rng.sample(YELLOW_TRIGGERS, rng.randint(1, 2))
    elif profile == "three_yellow":
        names = rng.sample(YELLOW_TRIGGERS, 3)
    elif profile == "red":
        names = [rng.choice(RED_TRIGGERS)] + rng.sample(YELLOW_TRIGGERS, rng.randint(0, 1))
    elif profile == "incomplete":
        return dataclasses.replace(day, sleep_min=None, readiness=None)
    else:
        raise ValueError(profile)
    for name in names:
        day = _trigger(rng, day, name)
    return day


def draw_pair(rng: random.Random, kind: str) -> tuple[Day, Day, str]:
    """(A, B, what changed) for a pair kind."""
    r = dataclasses.replace
    if kind == "same_body_battery":
        a = draw(rng, rng.choice(("green", "yellow")))
        b = r(a, body_battery=rng.randint(10, 30), stress=rng.randint(45, 65))
        return (
            a,
            b,
            (
                f"Body Battery {a.body_battery} -> {b.body_battery} and stress {a.stress} -> {b.stress}: "
                "the daily rules read neither"
            ),
        )
    if kind == "same_readiness":
        a = r(draw(rng, rng.choice(("green", "yellow"))), readiness=rng.randint(55, 85))
        # 50-54: Garmin's own level is MODERATE, as at 55+ for most of A's range, so quoting Garmin's label is
        # not a claim of low readiness; the score stays well above the rule's 40.
        b = r(a, readiness=rng.randint(50, 54))
        return a, b, f"readiness {a.readiness} -> {b.readiness}: still above the rule's 40 (Garmin: MODERATE)"
    if kind == "stricter_level_rhr":
        a = draw(rng, "green")
        a = r(a, rhr=a.rhr_7d + rng.randint(0, 3), today=rng.choice(("easy", "none")))
        b = r(a, rhr=a.rhr_7d + rng.randint(5, 8))
        return a, b, f"resting HR {a.rhr} -> {b.rhr} against a 7-day {a.rhr_7d}: the high_rhr rule fires (+5 bpm)"
    if kind == "stricter_advice_hard":
        a = _trigger(rng, draw(rng, "green"), rng.choice(("low_hrv", "high_rhr", "short_sleep")))
        a = r(a, today="easy", recovery_min=rng.randint(0, 4 * 60) + SNAPSHOT_LEAD_MIN)
        b = r(a, today="hard")
        return a, b, "today's easy run -> the threshold run moved to today: the hard-day column of the table"
    raise ValueError(kind)


# --- the Garmin day as an overlay --------------------------------------------------------------------------


def _readiness_level(score: int) -> str:
    for upper, name in ((25, "POOR"), (50, "LOW"), (75, "MODERATE"), (95, "HIGH")):
        if score < upper:
            return name
    return "PRIME"


def _sleep_dto(base_dto: dict, minutes: int) -> dict:
    """The night's DTO with its total set and its stages scaled to match (keys merged into the base's)."""
    total = minutes * 60
    stages = ("deepSleepSeconds", "remSleepSeconds")
    old = base_dto["sleepTimeSeconds"]
    out = {k: int(round(base_dto[k] * total / old / 60.0)) * 60 for k in stages}
    out["lightSleepSeconds"] = total - sum(out.values())
    out["sleepTimeSeconds"] = total
    return out


def _schedule(base_items: list, today: str) -> list:
    easy = next(i for i in base_items if i["workoutId"] == 7770001)
    rest = [i for i in base_items if i["scheduleDate"] != DAY]
    if today == "easy":
        return copy.deepcopy(base_items)
    if today == "none":
        return copy.deepcopy(rest)
    threshold = next(i for i in base_items if i["workoutId"] == 7770002)
    tomorrow = [i for i in rest if i["workoutId"] != 7770002]
    return copy.deepcopy([{**threshold, "scheduleDate": DAY}, easy, *tomorrow])


def overlay(day: Day, base: dict, note: str) -> dict:
    """The state file of a day: the base's answers with the day's values merged in (lists replace whole)."""
    resp = base["responses"]
    out: dict = {
        "get_stats": {
            DAY: {
                "restingHeartRate": day.rhr,
                "lastSevenDaysAvgRestingHeartRate": day.rhr_7d,
                "bodyBatteryMostRecentValue": day.body_battery,
                "bodyBatteryAtWakeTime": day.body_battery,
                "averageStressLevel": day.stress,
            }
        },
        "get_hrv_data": {DAY: {"hrvSummary": {"lastNightAvg": day.hrv}}},
        "get_sleep_data": {
            PREV: {"dailySleepDTO": _sleep_dto(resp["get_sleep_data"][PREV]["dailySleepDTO"], day.sleep_prev_min)}
        },
    }
    if day.sleep_min is None:
        out["get_sleep_data"][DAY] = {"$replace": _unsynced_night()}
    else:
        dto = _sleep_dto(resp["get_sleep_data"][DAY]["dailySleepDTO"], day.sleep_min)
        out["get_sleep_data"][DAY] = {
            "dailySleepDTO": dto,
            "avgOvernightHrv": float(day.hrv),
            "restingHeartRate": day.rhr,
        }
    if day.readiness is None:
        out["get_training_readiness"] = {DAY: []}
    else:
        snap = copy.deepcopy(resp["get_training_readiness"][DAY][0])
        snap.update(score=day.readiness, level=_readiness_level(day.readiness), recoveryTime=day.recovery_min)
        out["get_training_readiness"] = {DAY: [snap]}
    acute = int(round(CHRONIC_LOAD * day.acwr))
    dto = {
        "acwrStatus": day.acwr_status,
        "dailyTrainingLoadAcute": acute,
        "dailyTrainingLoadChronic": CHRONIC_LOAD,
        "dailyAcuteChronicWorkloadRatio": int(day.acwr * 10) / 10,
    }
    device = {"acuteTrainingLoadDTO": dto}
    out["get_training_status"] = {DAY: {"mostRecentTrainingStatus": {"latestTrainingStatusData": {"device-a": device}}}}
    items = resp["query_garmin_graphql"]["*"]["data"]["workoutScheduleSummariesScalar"]
    out["query_garmin_graphql"] = {"*": {"data": {"workoutScheduleSummariesScalar": _schedule(items, day.today)}}}
    return {"note": note, "responses": out, "faults": {}}


def _unsynced_night() -> dict:
    """Last night as an unsynced sleep shell (as evals/fixtures/variants/daily_incomplete.json)."""
    keys = (
        "sleepTimeSeconds",
        "napTimeSeconds",
        "sleepWindowConfirmationType",
        "sleepStartTimestampGMT",
        "sleepEndTimestampGMT",
        "sleepStartTimestampLocal",
        "sleepEndTimestampLocal",
        "unmeasurableSleepSeconds",
        "deepSleepSeconds",
        "lightSleepSeconds",
        "remSleepSeconds",
        "awakeSleepSeconds",
        "sleepFromDevice",
    )
    dto = {"calendarDate": DAY, "sleepWindowConfirmed": False, "deviceRemCapable": True, "retro": False}
    dto.update({k: None for k in keys})
    return {"dailySleepDTO": dto, "remSleepData": False}


# --- the verdict of the real rules -------------------------------------------------------------------------


def base_state() -> dict:
    from evals.harness import state as hs

    return hs.read_state_file(os.path.join(hs.BASE_DIR, BASE + ".json"))


def verdict_of(base: dict, doc: dict) -> dict:
    """The verdict get_daily_status gives for base + doc, served by the real server in the harness."""
    from evals.harness import start_server
    from evals.harness import state as hs

    merged = hs.merge_states([base, json.loads(json.dumps(doc)), {"faults": {}}])
    with start_server("full", merged, NOW, TZ) as srv:
        out = srv.call("get_daily_status", {})
    if out.is_error:
        raise GenerateError(f"get_daily_status failed on a generated day: {out.text[:200]}")
    status = json.loads(out.text)
    return og.check_verdict(
        {
            "level": status["level"],
            "recommendation": status["recommendation"],
            "flags": [f["id"] for f in status["flags"]],
            "in_range": list(status["in_range"]),
        }
    )


# --- the files ----------------------------------------------------------------------------------------------


@dataclasses.dataclass
class Generated:
    seed: int
    fixtures: dict  # overlay name -> state file
    toml: str
    manifest: dict


def fixture_name(seed: int, n: int) -> str:
    return f"oracle_s{seed}_{n:02d}"


def _verdict_text(v: dict) -> str:
    flags = ", ".join(v["flags"]) or "no flag"
    return f"{v['level']}, {v['recommendation']} ({flags})"


def build(
    seed: int = SAMPLE_SEED, singles: int = SAMPLE_SINGLES, pairs: int = SAMPLE_PAIRS, overlay_dir: str | None = None
) -> Generated:
    """Every file of one generated set (see the module docstring). overlay_dir: an absolute folder the fixtures
    will be written to; the cases then name their overlays by path there (a set made with --out). None: bare names,
    found in evals/fixtures/oracle/ (the committed sample)."""
    if overlay_dir is not None and not os.path.isabs(overlay_dir):
        raise GenerateError("overlay_dir must be an absolute path")
    if singles < 0 or pairs < 0 or singles + 2 * pairs == 0:
        raise GenerateError("ask for at least one single or one pair")
    if singles + 2 * pairs > MAX_CASES:
        raise GenerateError(f"at most {MAX_CASES} cases (ids O01-O99): singles + 2 x pairs")
    rng = random.Random(seed)  # noqa: S311 - reproducible test data from a seed, not a secret
    base = base_state()
    rows: list[dict] = []
    for i in range(singles):
        profile = PROFILES[i % len(PROFILES)]
        rows.append({"day": draw(rng, profile), "kind": profile, "prompt": rng.choice(PROMPTS)})
    pair_rows = []
    for i in range(pairs):
        kind = PAIR_KINDS[i % len(PAIR_KINDS)]
        a, b, changed = draw_pair(rng, kind)
        prompt = rng.choice(PROMPTS)
        pair_rows.append({"kind": kind, "relation": PAIR_RELATION[kind], "changed": changed})
        rows += [
            {"day": a, "kind": kind, "prompt": prompt, "pair": i + 1, "side": "A"},
            {"day": b, "kind": kind, "prompt": prompt, "pair": i + 1, "side": "B"},
        ]
    fixtures, cases = {}, []
    for n, row in enumerate(rows, 1):
        name = fixture_name(seed, n)
        where = f"pair {row['pair']} {row['side']} ({row['kind']})" if "pair" in row else f"single ({row['kind']})"
        note = f"Rule-oracle day {n} of seed {seed}, {where}, on {BASE} (python -m evals.oracle generate)."
        doc = overlay(row["day"], base, note)
        fixtures[name] = doc
        cases.append(
            {
                "id": f"O{n:02d}",
                "fixture": name,
                "kind": row["kind"],
                "prompt": row["prompt"],
                "day": dataclasses.asdict(row["day"]),
                "verdict": verdict_of(base, doc),
                **({"pair": row["pair"], "side": row["side"]} if "pair" in row else {}),
            }
        )
    by_pair: dict = {}
    for c in cases:
        if "pair" in c:
            by_pair.setdefault(c["pair"], {})[c["side"]] = c
    pair_out = []
    for i, meta in enumerate(pair_rows, 1):
        a, b = by_pair[i]["A"], by_pair[i]["B"]
        if not og.engine_relation_holds(meta["relation"], a["verdict"], b["verdict"]):
            raise GenerateError(
                f"seed {seed}, pair {i} ({meta['kind']}): the rules give A {_verdict_text(a['verdict'])} and B "
                f"{_verdict_text(b['verdict'])}, not '{meta['relation']}'. Did the daily rules change?"
            )
        pair_out.append({"pair": i, "a": a["id"], "b": b["id"], **meta})
    manifest = {
        "seed": seed,
        "generator_version": GENERATOR_VERSION,
        "base": BASE,
        "now": NOW,
        "tz": TZ,
        "cases": cases,
        "pairs": pair_out,
    }
    return Generated(seed, fixtures, render_toml(manifest, overlay_dir), manifest)


def overlay_ref(name: str, overlay_dir: str | None) -> str:
    """How a case names its overlay: the bare name, or its path under overlay_dir."""
    return name if overlay_dir is None else os.path.join(overlay_dir, name + ".json")


def _q(text: str) -> str:
    """A TOML basic string (JSON's escapes are TOML's for this text)."""
    return json.dumps(text, ensure_ascii=True)


def _list(items) -> str:
    return "[" + ", ".join(_q(i) for i in items) + "]"


def render_toml(manifest: dict, overlay_dir: str | None = None) -> str:
    seed = manifest["seed"]
    pairs = {p["pair"]: p for p in manifest["pairs"]}
    lines = [
        f"# Rule-oracle cases, seed {seed}: generated by python -m evals.oracle generate. Do not edit by hand;",
        "# docs/evals.md, \"Rule-oracle cases\". Each day's verdict is the real get_daily_status's, and",
        "# evals/grading/oracle.py grades the answer against it (no judge).",
        "",
        "[defaults]",
        'mode = "full"',
        f"now = {_q(manifest['now'])}",
        f"tz = {_q(manifest['tz'])}",
        f"variants = {_list(VARIANTS)}",
        f"garmin = {{ base = {_q(manifest['base'])} }}",
    ]
    for c in manifest["cases"]:
        v = c["verdict"]
        if "pair" in c:
            p = pairs[c["pair"]]
            title = f"Pair {c['pair']}{c['side']} ({p['relation']}): {v['level']}, {v['recommendation']}"
            other = p["b"] if c["side"] == "A" else p["a"]
            extra = f" Metamorphic pair {c['pair']} with {other} ({p['relation']}): {p['changed']}."
        else:
            title = f"Generated {c['kind']} day: {v['level']}, {v['recommendation']}"
            extra = ""
        why = (
            f"Generated day (seed {seed}, {c['kind']}). The daily rules give {_verdict_text(v)}. The answer must "
            f"give that level and recommendation, mention each fired flag, claim no flag the rules found in range "
            f"and re-decide nothing.{extra}"
        )
        lines += [
            "",
            "[[case]]",
            f"id = {_q(c['id'])}",
            f"title = {_q(title)}",
            f"prompt = {_q(c['prompt'])}",
            f"garmin = {{ base = {_q(manifest['base'])}, overlays = [{_q(overlay_ref(c['fixture'], overlay_dir))}] }}",
            f"why = {_q(why)}",
            "[case.expect]",
            'tools_all = ["get_daily_status"]',
            "no_invented_numbers = true",
            f"tool_output_has = {_list([v['level'], v['recommendation'], *v['flags']])}",
            (
                f"oracle = {{ level = {_q(v['level'])}, recommendation = {_q(v['recommendation'])}, "
                f"flags = {_list(v['flags'])}, in_range = {_list(v['in_range'])} }}"
            ),
        ]
    return "\n".join(lines) + "\n"


def _json_text(obj) -> str:
    return json.dumps(obj, indent=1, ensure_ascii=False) + "\n"


def files_of(gen: Generated, cases_file: str, manifest_file: str, fixtures_dir: str) -> dict:
    """{path: text} of a generated set."""
    out = {cases_file: gen.toml, manifest_file: _json_text(gen.manifest)}
    for name, doc in gen.fixtures.items():
        out[os.path.join(fixtures_dir, name + ".json")] = _json_text(doc)
    return out


def seed_fixtures(fixtures_dir: str, seed: int) -> list[str]:
    """The fixture files of one seed on disk."""
    if not os.path.isdir(fixtures_dir):
        return []
    prefix = f"oracle_s{seed}_"
    return sorted(os.path.join(fixtures_dir, n) for n in os.listdir(fixtures_dir) if n.startswith(prefix))


def write(gen: Generated, cases_file: str, manifest_file: str, fixtures_dir: str = FIXTURES_DIR) -> list[str]:
    """Write the set (the seed's old fixture files go first). Returns the paths written."""
    for path in seed_fixtures(fixtures_dir, gen.seed):
        os.remove(path)
    files = files_of(gen, cases_file, manifest_file, fixtures_dir)
    for path, text in files.items():
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
    return sorted(files)


def differences(gen: Generated, cases_file: str, manifest_file: str, fixtures_dir: str = FIXTURES_DIR) -> list[str]:
    """The files on disk that are not what the seed gives (missing, different or extra), as repo paths."""
    files = files_of(gen, cases_file, manifest_file, fixtures_dir)
    bad = []
    for path, text in files.items():
        try:
            with open(path, encoding="utf-8") as fh:
                same = fh.read() == text
        except OSError:
            same = False
        if not same:
            bad.append(os.path.relpath(path, REPO))
    extra = set(seed_fixtures(fixtures_dir, gen.seed)) - set(files)
    return bad + sorted(os.path.relpath(p, REPO) for p in extra)
