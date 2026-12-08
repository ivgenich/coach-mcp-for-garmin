"""Rule-oracle eval cases: Garmin days drawn from a seed, graded against the daily rules' own verdict.

    python -m evals.oracle generate              rewrite the committed sample (seed 1311)
    python -m evals.oracle generate --check      fail unless the sample is what the seed gives
    python -m evals.oracle generate --seed 7 --singles 30 --pairs 20 --out DIR
                                                 a larger set (cases in DIR, fixtures in evals/fixtures/oracle)
    python -m evals.oracle clean --seed 7        delete that set's fixture files
    python -m evals.oracle pairs RUN_DIR         the metamorphic pairs of a run, offline

generate.py draws each day, writes it as an overlay on the daily base (evals/fixtures/oracle/), and runs the
real get_daily_status over it in the eval harness: the level, recommendation, fired flags and in-range flags it
gives become the case's `oracle` expectation (evals/grading/oracle.py grades the answer against it). See
docs/evals.md, "Rule-oracle cases".
"""
