"""python -m evals.oracle: generate rule-oracle cases, delete a set's fixtures, check a run's pairs (see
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
    cases_file = gen_mod.CASES_FILE if sample else os.path.join(args.out, "oracle.toml")
    manifest = gen_mod.SAMPLE_MANIFEST if sample else os.path.join(args.out, "oracle.json")
    try:
        gen = gen_mod.build(args.seed, args.singles, args.pairs)
    except gen_mod.GenerateError as e:
        print(f"failed: {e}")
        return 1
    if args.check:
        bad = gen_mod.differences(gen, cases_file, manifest)
        for path in bad:
            print(f"differs from seed {args.seed}: {path}")
        print("ok: the files are what the seed gives" if not bad else "run python -m evals.oracle generate")
        return 1 if bad else 0
    for path in gen_mod.write(gen, cases_file, manifest):
        print(f"wrote {os.path.relpath(path, gen_mod.REPO) if path.startswith(gen_mod.REPO) else path}")
    if not sample:
        print(f"run it: python -m evals --cases-dir {args.out} run --dry-run (then without --dry-run, with a key)")
        print(f"afterwards: python -m evals.oracle clean --seed {args.seed}")
    return 0


def _clean(args) -> int:
    from evals.oracle import generate as gen_mod

    if args.seed == gen_mod.SAMPLE_SEED:
        print(f"refused: seed {gen_mod.SAMPLE_SEED} is the committed sample")
        return 2
    for path in gen_mod.seed_fixtures(gen_mod.FIXTURES_DIR, args.seed):
        os.remove(path)
        print(f"deleted {os.path.relpath(path, gen_mod.REPO)}")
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
    g.add_argument("--out", default=None, help="a folder for a larger set (default: the committed sample)")
    g.add_argument("--check", action="store_true", help="write nothing; fail unless the files are the seed's")
    c = sub.add_parser("clean", help="delete the fixture files of a generated set")
    c.add_argument("--seed", type=int, required=True)
    q = sub.add_parser("pairs", help="the metamorphic pairs of a run (offline)")
    q.add_argument("run_dir")
    q.add_argument("--manifest", default=gen_mod.SAMPLE_MANIFEST)
    args = p.parse_args(argv)
    return {"generate": _generate, "clean": _clean, "pairs": _pairs}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
