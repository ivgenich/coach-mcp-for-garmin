"""Hypothesis for the property tests, or a stand-in when it is not installed. No tests of its own.

The stdlib test leg runs without hypothesis: the property classes are then skipped
(`@unittest.skipUnless(HAVE_HYPOTHESIS, NEEDS_HYPOTHESIS)`), and the stand-ins below only let their modules
load: `st` and `HealthCheck` answer every attribute, call and `|` with themselves, `given`, `settings` and
`example` leave the test function as it is, `assume` is always true. Each test module imports the names it
uses from here and keeps its own PROPS (examples, deadline, health checks): those differ per module on
purpose.
"""

from __future__ import annotations

from typing import Any

try:
    from hypothesis import HealthCheck, assume, example, given, settings
    from hypothesis import strategies as st

    HAVE_HYPOTHESIS = True
except ImportError:  # the property classes are skipped; the stand-ins only let their modules load
    HAVE_HYPOTHESIS = False

    class _Absent:
        """Stands in for hypothesis.strategies: every attribute, call and | is itself."""

        def __getattr__(self, name: str) -> "_Absent":
            return self

        def __call__(self, *args: Any, **kwargs: Any) -> "_Absent":
            return self

        def __or__(self, other: Any) -> "_Absent":
            return self

    st = HealthCheck = _Absent()

    def given(*args: Any, **kwargs: Any) -> Any:
        def keep(fn: Any) -> Any:
            return fn

        return keep

    settings = example = given

    def assume(condition: Any) -> bool:
        return True


NEEDS_HYPOTHESIS = "needs hypothesis"

__all__ = ["HAVE_HYPOTHESIS", "NEEDS_HYPOTHESIS", "HealthCheck", "assume", "example", "given", "settings", "st"]
