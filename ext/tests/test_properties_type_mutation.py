"""One field of the wrong type, anywhere in Garmin's answers, through the four builders of a report (stdlib only):

    cd ext && python3 -m unittest discover -s tests -t tests -p test_properties_type_mutation.py -v

Garmin changes shapes without notice. Each run takes the synthetic fixtures, replaces one random value with one of
another type (or a number no sensor gives) and builds the report. Three things hold:

- it is built: one odd field costs that field, not the report (a course that is wholly unusable raises, on purpose);
- it is strict JSON: no NaN or Infinity;
- it is honest: a number that differs from the untouched report's comes with a new entry in "missing". A value that
  went away needs none here (null says so itself), and neither does "", 0 or an empty answer.

A fixed seed, so every run sees the same cases: a sample of (field, odd value) pairs, each at one random item of
its list or date. MUTATION_ALL=1 tries every pair (a minute or two; run it after a change to a parser).
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import random
import re
import unittest
from unittest import mock

import analyze_activity as aa
import compare_periods as cp
import course_profile
import daily_status as ds
import status_common as sc

import test_analyze_support as analyze_support
import test_compare_periods as compare_support
import test_weekly_status as weekly_support

ALL = os.environ.get("MUTATION_ALL") == "1"
SEED = 145
ODD = ("odd", 7, True, [], [1], ["x"], {}, {"a": 1}, 1e308, float("inf"), float("nan"), 10**400)
# Ordinary empty values, read as null: the report is built, and the number that went away needs no word.
EMPTY = ("", 0)
VOLATILE = {"generated_at", "sources", "thresholds", "missing"}


def places(node, path=()):
    """Every place of a JSON value that can hold something else: dict values and list items, any depth."""
    items = node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ()
    for key, value in items:
        yield path + (key,), value
        yield from places(value, path + (key,))


def odd_for(value):
    """The odd values for a place: another type than its own, or a number out of any range; a null place none (what
    Garmin would put there is not known from the fixture)."""
    if value is None:
        return list(EMPTY)
    number = isinstance(value, (int, float)) and not isinstance(value, bool)
    out = []
    for odd in ODD:
        if number and isinstance(odd, (int, float)) and not isinstance(odd, bool) and odd == 7:
            continue
        if not number and type(odd) is type(value):
            continue
        if isinstance(value, bool) and isinstance(odd, (int, float)):
            continue
        out.append(odd)
    return out + list(EMPTY)


def is_empty(path, value, odd):
    """Whether `odd` is an ordinary empty value at `path`, where `value` was: "" or 0, or {} for a whole answer that is
    a list (an HTTP 204 reads as that)."""
    if odd == {}:
        return len(path) == 1 and isinstance(value, list)
    return any(type(odd) is type(e) and odd == e for e in EMPTY)


def replaced(root, path, value):
    out = copy.deepcopy(root)
    node = out
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    return out


def nothing(path, odd):
    return False


def cases(root, count, skip=nothing):
    """`count` seeded (path, odd value) pairs, or one for every field and odd value with MUTATION_ALL=1. Items of a
    list and dates or ids used as keys count as one field."""
    rng = random.Random(SEED)
    fields = {}
    for path, value in places(root):
        shape = tuple("#" if isinstance(k, int) or re.fullmatch(r"[0-9a-f-]{5,}", k) else k for k in path)
        for i, odd in enumerate(odd_for(value)):
            if not skip(shape, odd):
                fields.setdefault((shape, type(value).__name__, i), []).append((path, odd))
    every = [rng.choice(same) for same in fields.values()]
    return every if ALL else rng.sample(every, min(count, len(every)))


def numbers(node, path=()):
    """{path: value} of every number of an answer, the volatile parts left out."""
    if isinstance(node, dict):
        return {p: v for k, x in node.items() if k not in VOLATILE for p, v in numbers(x, path + (k,)).items()}
    if isinstance(node, list):
        return {p: v for i, x in enumerate(node) for p, v in numbers(x, path + (i,)).items()}
    return {path: node} if isinstance(node, (int, float)) and not isinstance(node, bool) else {}


def missing_of(answer):
    return {json.dumps(m, sort_keys=True) for m in answer.get("missing") or []}


class Base(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def check(self, build, root, count, *, skip=nothing, raises=()):
        plain = build(root)
        want, gaps = numbers(plain), missing_of(plain)
        for path, odd in cases(root, count, skip):
            with self.subTest(path=path, odd=repr(odd)[:20]):
                try:
                    answer = build(replaced(root, path, odd))
                except raises:
                    continue
                json.dumps(answer, allow_nan=False)
                changed = {p: v for p, v in numbers(answer).items() if want.get(p) != v}
                before = root
                for key in path:
                    before = before[key]
                if changed and not is_empty(path, before, odd) and not missing_of(answer) - gaps:
                    self.fail(f"numbers changed and nothing is missing: {dict(list(changed.items())[:4])}")


class Weekly(Base):
    def test_one_odd_field_costs_only_that_field(self):
        def build(fx):
            return weekly_support.build(weekly_support.FakeClient(fx))

        def skip(shape, odd):
            # vo2MaxPreciseValue falls back to Garmin's own whole VO2max; the fake answers a falsy day with its
            # empty shell, so an odd one never reaches the report
            return shape[-1] == "vo2MaxPreciseValue" or (shape[-1] == "#" and not odd)

        self.check(build, weekly_support.FX, 400, skip=skip)


class Compare(Base):
    def test_one_odd_field_costs_only_that_field(self):
        spans = dict(zip(cp.NAMES, cp.resolve_periods("2026-03-02", "2026-03-08", "", "", compare_support.NOW.date())))

        def build(items):
            results = {name: {"ok": True, "data": items[name]} for name in spans}
            return cp.comparison_from(results, spans, compare_support.TZ, None)

        root = {
            name: [
                a
                for a in compare_support.ACTIVITIES
                if start.isoformat() <= a["startTimeLocal"][:10] <= end.isoformat()
            ]
            for name, (start, end) in spans.items()
        }
        self.check(build, root, 800)


class Analysis(Base):
    def test_one_odd_field_costs_only_that_field(self):
        def skip(shape, odd):
            # the fake picks the day's activities by their start, as Garmin does, and takes a falsy answer for none
            return shape[0] == "activities" and (shape[-1] == "startTimeLocal" or not odd)

        for name in analyze_support.NAMES:
            data = analyze_support.fixture(name)

            def build(responses, number=data["activity_id"]):
                client = analyze_support.FakeClient({"responses": responses})
                with mock.patch.object(ds, "_upstream", analyze_support.upstream):
                    return asyncio.run(aa.build_analysis(client, number, "detailed"))

            with self.subTest(fixture=name):
                self.check(build, data["responses"], 120, skip=skip, raises=(sc.NoData,))


class Course(Base):
    def test_one_odd_field_costs_only_that_field(self):
        points = [
            {"distance": i * 50.0, "elevation": 100.0 + max(0, i - 20) * 3.0, "latitude": 31.0, "longitude": i / 2000.0}
            for i in range(60)
        ]
        root = {
            "courseId": 7,
            "courseName": "Hill loop",
            "activityTypePk": 10,
            "elevationGainMeter": 117.0,
            "elevationLossMeter": 3.0,
            "geoPoints": points,
        }
        self.check(course_profile.analyze_course, root, 400, raises=(ValueError,))


if __name__ == "__main__":
    unittest.main()
