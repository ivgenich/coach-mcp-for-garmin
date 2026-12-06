"""Run one target of fuzz_targets.py under atheris, a coverage-guided fuzzer for Python built on libFuzzer.

    python -B ext/tests/fuzz/fuzz_atheris.py TARGET [CORPUS_FOLDER ...] [-libFuzzer_option=value ...]

TARGET is a name of fuzz_targets.TARGETS; every other argument goes to libFuzzer. libFuzzer writes the new
inputs it finds into the first corpus folder, so give an empty folder first and the target's seed folder
(ext/tests/fixtures/fuzz/TARGET/) after it, and its dictionary with -dict=ext/tests/fixtures/fuzz/TARGET.dict.
An input that fails the target is written as crash-<sha1> (where -artifact_prefix says) and the run exits
non-zero; -max_total_time=N stops a clean run after N seconds. CI's fuzz job runs every target for 60 seconds.

atheris has wheels for Linux x86_64 only (config/requirements-fuzz.txt pins it by hash). Elsewhere, the unit
test runs the same targets on their seeds and on random inputs:
cd ext && python3 -m unittest discover -s tests -t tests -p test_fuzz_targets.py
"""

import os
import sys

import atheris

HERE = os.path.dirname(os.path.abspath(__file__))
EXT = os.path.dirname(os.path.dirname(HERE))


def main(argv):
    for path in (HERE, EXT):
        if path not in sys.path:
            sys.path.insert(0, path)
    # Imported inside the block, so atheris adds its coverage hooks to the targets and to the modules they test.
    with atheris.instrument_imports():
        import fuzz_targets
    if len(argv) < 2 or argv[1] not in fuzz_targets.TARGETS:
        names = ", ".join(sorted(fuzz_targets.TARGETS))
        program = os.path.basename(argv[0]) if argv else "fuzz_atheris.py"
        print(f"usage: {program} TARGET [libFuzzer arguments]; TARGET is one of: {names}", file=sys.stderr)
        return 2
    atheris.Setup([argv[0], *argv[2:]], fuzz_targets.TARGETS[argv[1]])
    atheris.Fuzz()  # libFuzzer ends the process; it returns only when stubbed in the tests
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
