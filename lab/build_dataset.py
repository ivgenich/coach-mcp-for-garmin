"""The plan-edit dataset (lab/README.md step 2): varied plans, accepted edit lists, requests in words, negatives.

  python3 lab/build_dataset.py [--seed 0] [--train 3000 --val 300 --test 200] [--variants 150 --test-cases 8
                               --val-cases 12 --test-families G5,G7] [--he 0.1] [--neg 0.15] [--out lab/data]

writes, under --out (never committed):

  cases.jsonl              one variant per line: its spec (variations.case_from_spec rebuilds it) and its split
  train/val/test.jsonl     {id, case_id, split, plan_summary, request, expected, kind, lang, meta}
  persona.jsonl            the hand-written test set lab/testsets/persona_requests.jsonl in the same format
                           (real.jsonl too, from real_requests.jsonl, when that file exists)
  manifest.json            the plan rules version the build ran on, its arguments, the rows per file and the
                           data's fingerprint (sha256 per file and in all; lab/gate.py names a dataset by it)

- Base cases are variants of the golden run plans (variations.py), split whole: a test plan never appears in
  train or val. Every variant of G5 and G7 (--test-families) is test: those goldens are reserved for the
  hand-written test set in lab/testsets/, so train and val hold nothing derived from them.
- "doable" rows: an edit list from gen_edits (accepted by the engine, changes the plan), rendered as 1-3
  requests from the template bank (phrasing.py); expected is that edit list.
- "refuse" rows (about --neg of each split): a request that would add load or break a rule; expected [].
  meta.implied is the edit the request implies, and verify_negative checks it: the engine refuses it, or no
  edit kind can do it at all (adding a session, making a run harder).
- lang "en" or "he" (Hebrew, a small template bank, about --he of the rows).

Seeded and deterministic: the same arguments give the same files.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import math
import os
import random
import sys
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

import gen_edits as ge
import phrasing as ph
import plan_cases as pc
import reward as rw
import variations as va
from plan_cases import pe

SPLITS = ("train", "val", "test")
DEFAULT_OUT = os.path.join(pc.HERE, "data")
NEG_KINDS = (
    "longer_long",
    "longer_run",
    "raise_week",
    "rest_day_move",
    "other_week_move",
    "add_session",
    "harder",
    "edit_race",
)
NEG_WEIGHTS = (0.17, 0.13, 0.15, 0.14, 0.08, 0.15, 0.10, 0.08)
PSEUDO_KINDS = ("add_session", "harder")  # what the request asks has no edit kind at all
N_PHRASINGS, PHRASING_WEIGHTS = (1, 2, 3), (0.4, 0.35, 0.25)


class Split:
    """The base cases of one split, read once."""

    def __init__(self, name: str, specs: Sequence[Dict[str, Any]], cases: Mapping[str, pc.PlanCase]) -> None:
        self.name = name
        self.specs = list(specs)
        self.bases = [ge.Base(cases[s["case_id"]]) for s in specs]
        self.views = {b.case.case_id: ph.PlanView(b.plan, b.case.snap.today) for b in self.bases}
        self.summaries = {b.case.case_id: pc.summarize(b.plan, None, b.case.snap.today) for b in self.bases}


TEST_FAMILIES = ("G5", "G7")  # reserved for test whole: a hand-written test set (lab/testsets/) uses these goldens


def split_cases(
    n_variants: int,
    n_test: int,
    n_val: int,
    seed: int,
    stats: Optional[Dict[str, Any]] = None,
    test_families: Sequence[str] = TEST_FAMILIES,
) -> Tuple[Dict[str, List[Dict[str, Any]]], Dict[str, pc.PlanCase]]:
    """The variants, split whole: every variant of a golden in test_families goes to test (none of them is ever in
    train or val); of the others, n_test more go to test, n_val to val and the rest to train."""
    pairs = list(va.generate(n_variants, seed, stats=stats))
    order = list(range(len(pairs)))
    random.Random(f"{seed}-split").shuffle(order)
    specs: Dict[str, List[Dict[str, Any]]] = {"test": [], "val": [], "train": []}
    rank = 0
    for idx in order:
        spec = pairs[idx][0]
        if spec["base"] in test_families:
            split = "test"
        else:
            split = "test" if rank < n_test else "val" if rank < n_test + n_val else "train"
            rank += 1
        specs[split].append(dict(spec, split=split))
    for s in specs.values():
        s.sort(key=lambda x: x["case_id"])
    return specs, {spec["case_id"]: case for spec, case in pairs}


# --- negatives ----------------------------------------------------------------------------------------------


def sample_negative(rng: random.Random, base: ge.Base, kind: str) -> Optional[Tuple[Dict[str, Any], Dict[str, Any]]]:
    """(implied edit, info for the template) for a negative of `kind`, or None when the plan has nothing for it."""
    d: Any  # a date or its ISO text
    sessions = base.sessions
    if kind == "longer_long":
        pool = [s for s in sessions if s["role"] == "long"]
        if not pool:
            return None
        s = rng.choice(pool)
        km = math.ceil(s["km"]) + rng.randint(3, 10)
        return {"kind": "cap_long", "date": s["date"], "km": km}, {"s": s, "km": km}
    if kind == "longer_run":
        pool = [s for s in sessions if s["role"] in ("easy", "strides")]
        if not pool:
            return None
        s = rng.choice(pool)
        km = math.ceil(s["km"]) + rng.randint(2, 6)
        return {"kind": "cap_km", "date": s["date"], "km": km}, {"s": s, "km": km}
    if kind == "raise_week":
        w = rng.choice(base.weeks)[0]
        km = math.ceil(w["planned_km"]) + rng.randint(5, 15)
        return {"kind": "cap_week_km", "week_start": w["start"], "km": km}, {"w": w["start"], "km": km}
    if kind == "rest_day_move":
        w, ss, days = rng.choice(base.weeks)
        rest = [d for d in days if d.weekday() in base.rest_days]
        if not rest:
            return None
        s, d = rng.choice(ss), rng.choice(rest)
        return {"kind": "move", "key": s["key"], "date": d.isoformat()}, {"s": s, "d": d.isoformat()}
    if kind == "other_week_move":
        s = rng.choice(sessions)
        d = (pe.dt.date.fromisoformat(s["date"]) + pe.dt.timedelta(days=7)).isoformat()
        if d >= base.case.inputs.race_date.isoformat():
            return None
        return {"kind": "move", "key": s["key"], "date": d}, {"s": s, "d": d}
    if kind == "add_session":
        w, ss, days = rng.choice(base.weeks)
        taken = {x["date"] for x in w["sessions"]}
        free = [d for d in days if d.isoformat() not in taken]
        if not free:
            return None
        d = rng.choice(free).isoformat()
        return {"kind": "add_session", "date": d}, {"d": d}
    if kind == "harder":
        pool = [s for s in sessions if s["role"] == "easy"]
        if not pool:
            return None
        s = rng.choice(pool)
        return {"kind": "harder", "date": s["date"]}, {"s": s}
    # edit_race: drop the A race or a B race
    today = base.case.snap.today.isoformat()
    races = [
        s for w in base.plan["weeks"] for s in w["sessions"] if s["role"] in ("race", "b_race") and s["date"] > today
    ]
    if not races:
        return None
    s = rng.choice(races)
    return {"kind": "rest", "date": s["date"]}, {"d": s["date"]}


def verify_negative(
    case: pc.PlanCase, implied: Mapping[str, Any], base_plan: Optional[Mapping[str, Any]] = None
) -> Optional[str]:
    """Why the request is not doable ("refused:<rule>", "no_edit_kind"), or None when it is doable after all."""
    if implied["kind"] in PSEUDO_KINDS:
        if implied["kind"] in pe.OVERRIDE_KINDS:
            return None
        plan = base_plan or pc.build(case)
        on_day = [s for w in plan["weeks"] for s in w["sessions"] if s["date"] == implied["date"]]
        if implied["kind"] == "add_session" and on_day:
            return None  # the day has a run already: "add" would be read as a change to it
        if implied["kind"] == "harder" and not (on_day and on_day[0]["role"] == "easy"):
            return None
        return "no_edit_kind"
    plan = pc.build(case, rw.parse_completion(json.dumps([implied])))
    if plan["overrides"]["refused"]:
        return "refused:" + plan["overrides"]["refused"][0]["rule"]
    if not rw.engine_ok(plan):
        return "refused:invariant"
    return None


# --- rows ---------------------------------------------------------------------------------------------------


def _lang(rng: random.Random, he: float) -> str:
    return "he" if rng.random() < he else "en"


def doable_rows(split: Split, n: int, seed: int, he: float, stats: Dict[str, Any]) -> Iterator[Dict[str, Any]]:
    if n <= 0 or not split.bases:
        return
    rng = random.Random(f"{seed}-{split.name}-words")
    gen_stats: Dict[str, Any] = {}
    made, seen = 0, set()
    for row in ge.generate(max(n, 1), seed=seed * 7 + SPLITS.index(split.name), bases=split.bases, stats=gen_stats):
        v = split.views[row["case_id"]]
        for _ in range(rng.choices(N_PHRASINGS, PHRASING_WEIGHTS)[0]):
            lang = _lang(rng, he)
            text = ph.request(rng, row["edits"], v, lang)
            if (row["case_id"], text) in seen:
                continue
            seen.add((row["case_id"], text))
            made += 1
            yield {
                "case_id": row["case_id"],
                "request": text,
                "expected": row["edits"],
                "kind": "doable",
                "lang": lang,
                "meta": {"edit_kinds": [e["kind"] for e in row["edits"]], "effect": row["effect_fingerprint"]},
            }
            if made >= n:
                stats.setdefault("edit_lists", {})[split.name] = gen_stats.get("accepted", 0)
                return
    stats.setdefault("edit_lists", {})[split.name] = gen_stats.get("accepted", 0)


def negative_rows(split: Split, n: int, seed: int, he: float, stats: Dict[str, Any]) -> Iterator[Dict[str, Any]]:
    if n <= 0 or not split.bases:
        return
    rng = random.Random(f"{seed}-{split.name}-neg")
    made, tries, seen = 0, 0, set()
    dropped = stats.setdefault("neg_dropped", collections.Counter())
    while made < n and tries < 50 * max(n, 1):
        tries += 1
        base = rng.choice(split.bases)
        kind = rng.choices(NEG_KINDS, NEG_WEIGHTS)[0]
        picked = sample_negative(rng, base, kind)
        if picked is None:
            continue
        implied, info = picked
        why = verify_negative(base.case, implied, base.plan)
        if why is None:
            dropped[kind] += 1
            continue
        lang = _lang(rng, he)
        text = ph.negative_request(rng, kind, info, split.views[base.case.case_id], lang)
        if (base.case.case_id, text) in seen:
            continue
        seen.add((base.case.case_id, text))
        made += 1
        yield {
            "case_id": base.case.case_id,
            "request": text,
            "expected": [],
            "kind": "refuse",
            "lang": lang,
            "meta": {"neg_type": kind, "implied": implied, "why": why},
        }


# Files made from the splits by later steps (agent/run.py episodes, the notebook's paraphrases).
DERIVED = ("episodes.jsonl", "train_para.jsonl")


def build(
    sizes: Mapping[str, int],
    seed: int = 0,
    n_variants: int = 150,
    n_test_cases: int = 8,
    n_val_cases: int = 12,
    he: float = 0.1,
    neg: float = 0.15,
    stats: Optional[Dict[str, Any]] = None,
    test_families: Sequence[str] = TEST_FAMILIES,
) -> Tuple[Dict[str, List[Dict[str, Any]]], List[Dict[str, Any]]]:
    """({split: rows}, case specs with their split)."""
    st = stats if stats is not None else {}
    st["variants"] = {}
    specs, cases = split_cases(n_variants, n_test_cases, n_val_cases, seed, st["variants"], test_families)
    out: Dict[str, List[Dict[str, Any]]] = {}
    for name in SPLITS:
        split = Split(name, specs[name], cases)
        n = int(sizes.get(name, 0))
        n_neg = int(round(neg * n))
        rows = list(doable_rows(split, n - n_neg, seed, he, st)) + list(negative_rows(split, n_neg, seed, he, st))
        random.Random(f"{seed}-{name}-order").shuffle(rows)
        for i, r in enumerate(rows):
            r.update(id=f"{name}-{i:05d}", split=name, plan_summary=split.summaries[r["case_id"]])
        keys = ("id", "case_id", "split", "plan_summary", "request", "expected", "kind", "lang", "meta")
        out[name] = [{k: r[k] for k in keys} for r in rows]
    return out, [s for name in SPLITS for s in specs[name]]


def load_cases(path: str) -> Dict[str, pc.PlanCase]:
    """The variants of a cases.jsonl, by id (what reward needs for a row's case_id), plus the golden run plans
    (G1-G8), which the hand-written test sets (persona.jsonl, real.jsonl) use. Variant ids are V0001..., so the
    two never collide."""
    goldens = pc.load_cases()
    out = dict(goldens)
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                spec = json.loads(line)
                out[spec["case_id"]] = va.case_from_spec(spec, goldens)
    return out


TESTSETS = os.path.join(pc.HERE, "testsets")
TESTSET_SPLITS = {"persona": "persona_requests.jsonl", "real": "real_requests.jsonl"}


def testset_rows(path: str, split: str, goldens: Optional[Mapping[str, pc.PlanCase]] = None) -> List[Dict[str, Any]]:
    """A hand-written test set (lab/testsets/*.jsonl, checked by check_testset.py) in the row format of the
    generated splits, so predict.py and evaluate.py score it the same way. kind stays doable / refuse /
    agent_only (an agent_only row needs a question, so its single-step answer is [])."""
    goldens = goldens if goldens is not None else pc.load_cases()
    summaries: Dict[str, str] = {}
    out = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            r = json.loads(line)
            cid = r["case"]
            if cid not in summaries:
                summaries[cid] = pc.case_summary(goldens[cid])
            out.append(
                {
                    "id": f"{split}-{r['id']}",
                    "case_id": cid,
                    "split": split,
                    "plan_summary": summaries[cid],
                    "request": r["request"],
                    "expected": r["expected"],
                    "kind": r["kind"],
                    "lang": r["lang"],
                    "meta": {k: r[k] for k in ("source", "persona", "category", "why", "alt") if k in r},
                }
            )
    return out


def write_testsets(out_dir: str, src: str = TESTSETS) -> Dict[str, int]:
    """Write persona.jsonl (and real.jsonl when lab/testsets/real_requests.jsonl exists); {split: rows}."""
    goldens = pc.load_cases()
    written = {}
    for split, name in TESTSET_SPLITS.items():
        path = os.path.join(src, name)
        if not os.path.exists(path):
            continue
        rows = testset_rows(path, split, goldens)
        with open(os.path.join(out_dir, f"{split}.jsonl"), "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        written[split] = len(rows)
    return written


# What the fingerprint covers: the files a model trains and is scored on. real.jsonl (the owner's own requests,
# never committed) is left out, so the same build has the same fingerprint on every machine.
FINGERPRINT_FILES = ("cases.jsonl", "train.jsonl", "val.jsonl", "test.jsonl", "persona.jsonl")
MANIFEST = "manifest.json"


def fingerprint(folder: str) -> Dict[str, Any]:
    """{"sha256": the data's fingerprint, "files": {name: sha256, or None when the file is absent}}. The
    fingerprint is the sha256 of the lines "<name> <sha256>" ("-" for an absent file) in FINGERPRINT_FILES order."""
    files: Dict[str, Optional[str]] = {}
    for name in FINGERPRINT_FILES:
        path = os.path.join(folder, name)
        if not os.path.exists(path):
            files[name] = None
            continue
        digest = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                digest.update(chunk)
        files[name] = digest.hexdigest()
    joined = "".join(f"{name} {files[name] or '-'}\n" for name in FINGERPRINT_FILES)
    return {"sha256": hashlib.sha256(joined.encode("utf-8")).hexdigest(), "files": files}


def write_manifest(folder: str, args: Mapping[str, Any], rows: Mapping[str, int]) -> Dict[str, Any]:
    """Write <folder>/manifest.json for the files a build just wrote there; returns it."""
    manifest = {"plan_rules_version": pe.RULES_VERSION, "args": dict(args), "rows": dict(rows), **fingerprint(folder)}
    with open(os.path.join(folder, MANIFEST), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=1, sort_keys=True)
        fh.write("\n")
    return manifest


def read_manifest(folder: str) -> Dict[str, Any]:
    """The manifest of a data folder, checked against the files: SystemExit when it is missing or a file changed
    after the build."""
    path = os.path.join(folder, MANIFEST)
    try:
        with open(path, encoding="utf-8") as fh:
            manifest = json.load(fh)
    except (OSError, ValueError) as e:
        raise SystemExit(f"no readable {path} ({e}): rebuild the data with lab/build_dataset.py") from e
    now = fingerprint(folder)
    if manifest.get("sha256") != now["sha256"]:
        changed = [n for n in FINGERPRINT_FILES if (manifest.get("files") or {}).get(n) != now["files"][n]]
        raise SystemExit(
            f"{folder} changed after its build ({', '.join(changed)}): rebuild it with lab/build_dataset.py"
        )
    return manifest


def describe(
    rows: Mapping[str, Sequence[Mapping[str, Any]]], specs: Sequence[Mapping[str, Any]], stats: Mapping[str, Any]
) -> str:
    lines = []
    v = stats.get("variants", {})
    lines.append(f"variants: kept {v.get('kept')} of {v.get('tries')} tried ({dict(v.get('why', {}))})")
    for name in SPLITS:
        rs = rows.get(name, [])
        kinds = collections.Counter(r["kind"] for r in rs)
        langs = collections.Counter(r["lang"] for r in rs)
        cases = {r["case_id"] for r in rs}
        chars = [len(r["plan_summary"]) for r in rs] or [0]
        fams = sorted({s["base"] for s in specs if s["split"] == name})
        lines.append(
            f"{name}: {len(rs)} rows, {len(cases)} plans from {','.join(fams)}, doable {kinds['doable']} / refuse "
            f"{kinds['refuse']}, langs {dict(langs)}, summary chars mean {sum(chars) // len(chars)} max "
            f"{max(chars)}, edit lists {stats.get('edit_lists', {}).get(name)}"
        )
    all_rows = [r for name in SPLITS for r in rows.get(name, [])]
    ek = collections.Counter(k for r in all_rows if r["kind"] == "doable" for k in r["meta"]["edit_kinds"])
    nk = collections.Counter(r["meta"]["neg_type"] for r in all_rows if r["kind"] == "refuse")
    why = collections.Counter(r["meta"]["why"] for r in all_rows if r["kind"] == "refuse")
    lines.append(f"edit kinds in doable rows: {dict(ek.most_common())}")
    lines.append(f"negative types: {dict(nk.most_common())}; why: {dict(why.most_common())}")
    lines.append(f"negatives dropped (doable after all): {dict(stats.get('neg_dropped', {}))}")
    dist = collections.Counter(s["inputs"]["race_distance"] for s in specs)
    lines.append(f"plan distances: {dict(dist)}")
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--train", type=int, default=3000)
    ap.add_argument("--val", type=int, default=300)
    ap.add_argument("--test", type=int, default=200)
    ap.add_argument("--variants", type=int, default=150)
    ap.add_argument("--test-cases", type=int, default=8, help="test plans besides the --test-families variants")
    ap.add_argument(
        "--test-families",
        default=",".join(TEST_FAMILIES),
        help="goldens whose variants are all test, never train or val (default G5,G7)",
    )
    ap.add_argument("--val-cases", type=int, default=12)
    ap.add_argument("--he", type=float, default=0.1, help="share of Hebrew requests")
    ap.add_argument("--neg", type=float, default=0.15, help="share of must-refuse requests")
    ap.add_argument("--out", default=DEFAULT_OUT)
    args = ap.parse_args(argv)
    stats: Dict[str, Any] = {}
    rows, specs = build(
        {"train": args.train, "val": args.val, "test": args.test},
        args.seed,
        args.variants,
        args.test_cases,
        args.val_cases,
        args.he,
        args.neg,
        stats,
        tuple(f for f in args.test_families.split(",") if f),
    )
    os.makedirs(args.out, exist_ok=True)
    for name in DERIVED:  # built from the old splits: stale once the splits change
        path = os.path.join(args.out, name)
        if os.path.exists(path):
            os.remove(path)
            print(f"removed the stale {path} (rebuild it from the new splits)", file=sys.stderr)
    with open(os.path.join(args.out, "cases.jsonl"), "w", encoding="utf-8") as fh:
        for s in specs:
            fh.write(json.dumps(s, ensure_ascii=False) + "\n")
    for name in SPLITS:
        with open(os.path.join(args.out, f"{name}.jsonl"), "w", encoding="utf-8") as fh:
            for r in rows[name]:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(describe(rows, specs, stats), file=sys.stderr)
    hand = write_testsets(args.out)
    print(f"hand-written test sets: {hand}", file=sys.stderr)
    settings = {k: v for k, v in vars(args).items() if k != "out"}  # no local path in the manifest
    counts = {"cases": len(specs), **{n: len(rows[n]) for n in SPLITS}, **hand}
    manifest = write_manifest(args.out, settings, counts)
    print(f"plan rules v{manifest['plan_rules_version']}, data sha256 {manifest['sha256']}", file=sys.stderr)
    short = [n for n in SPLITS if len(rows[n]) < getattr(args, n)]
    if short:
        print(f"fewer rows than asked in: {short}", file=sys.stderr)
    return 1 if short else 0


if __name__ == "__main__":
    sys.exit(main())
