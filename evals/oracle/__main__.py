"""python -m evals.oracle: generate rule-oracle cases, check a run's pairs (see
evals/oracle/__init__.py and docs/evals.md, "Rule-oracle cases"). No command here calls a model.

Exit status: 0 done; 1 the files differ from the seed (--check) or generation failed; 2 bad usage.
"""

from __future__ import annotations

import argparse
import os
import sys


def _generate(args) -> int:
    from evals.oracle import generate as gen_mod

    sample = args.out is None
    if sample and (args.seed, args.singles, args.pairs) != (
        gen_mod.SAMPLE_SEED,
        gen_mod.SAMPLE_SINGLES,
        gen_mod.SAMPLE_PAIRS,
    ):
        print("refused: another seed or size needs --out DIR (evals/cases/oracle.toml is the committed sample)")
        return 2
    if not sample and args.seed == gen_mod.SAMPLE_SEED:
        print(f"refused: seed {gen_mod.SAMPLE_SEED} is the committed sample's; pick another seed for --out")
        return 2
    out = None if sample else os.path.abspath(args.out)
    cases_file = gen_mod.CASES_FILE if out is None else os.path.join(out, "oracle.toml")
    manifest = gen_mod.SAMPLE_MANIFEST if out is None else os.path.join(out, "oracle.json")
    # A larger set keeps its days under --out too, so nothing lands in the tracked evals/fixtures/oracle/.
    fixtures_dir = gen_mod.FIXTURES_DIR if out is None else os.path.join(out, "fixtures")
    try:
        gen = gen_mod.build(args.seed, args.singles, args.pairs, overlay_dir=None if out is None else fixtures_dir)
    except gen_mod.GenerateError as e:
        print(f"failed: {e}")
        return 1
    if args.check:
        bad = gen_mod.differences(gen, cases_file, manifest, fixtures_dir)
        for path in bad:
            print(f"differs from seed {args.seed}: {path}")
        print("ok: the files are what the seed gives" if not bad else "run python -m evals.oracle generate")
        return 1 if bad else 0
    for path in gen_mod.write(gen, cases_file, manifest, fixtures_dir):
        print(f"wrote {os.path.relpath(path, gen_mod.REPO) if path.startswith(gen_mod.REPO) else path}")
    if not sample:
        print(f"run it: python -m evals --cases-dir {out} run --dry-run (then without --dry-run, with a key)")
        print(f"afterwards: delete {out}")
    return 0


def _pairs(args) -> int:
    from evals.oracle import pairs

    manifest = pairs.load_manifest(args.manifest)
    print(pairs.report(pairs.pair_results(manifest, pairs.load_transcripts(args.run_dir))))
    return 0


def main(argv=None) -> int:
    from evals.oracle import generate as gen_mod

    p = argparse.ArgumentParser(prog="python -m evals.oracle", description="Rule-oracle eval cases.")
    sub = p.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate", help="draw the cases from a seed and grade each day with the real rules")
    g.add_argument("--seed", type=int, default=gen_mod.SAMPLE_SEED)
    g.add_argument("--singles", type=int, default=gen_mod.SAMPLE_SINGLES)
    g.add_argument("--pairs", type=int, default=gen_mod.SAMPLE_PAIRS)
    g.add_argument(
        "--out",
        default=None,
        help="a folder for a larger set: its cases, manifest and days (default: the committed sample)",
    )
    g.add_argument("--check", action="store_true", help="write nothing; fail unless the files are the seed's")
    q = sub.add_parser("pairs", help="the metamorphic pairs of a run (offline)")
    q.add_argument("run_dir")
    q.add_argument("--manifest", default=gen_mod.SAMPLE_MANIFEST)
    args = p.parse_args(argv)
    return {"generate": _generate, "pairs": _pairs}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
