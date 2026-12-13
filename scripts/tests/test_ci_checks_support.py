"""Shared helpers of the tests of scripts/ci-checks.py (test_ci_checks*.py): the loader and the paths."""

from __future__ import annotations

import contextlib
import importlib.util
import os
import sys
from unittest import mock


HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
HASH = "--hash=sha256:" + "a" * 64


def load():
    spec = importlib.util.spec_from_file_location("ci_checks", os.path.join(ROOT, "scripts", "ci-checks.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CADDY = "caddy:2.11.9@sha256:" + "b" * 64


IMAGE = "ghcr.io/ivgenich/coach-mcp-for-garmin"


_UNSET = object()


@contextlib.contextmanager
def patch_cc(cc, name, *args, **kwargs):
    """mock.patch.object(cc, name, ...) on the loaded scripts/ci-checks.py and on every module of its package
    scripts/cichecks/ that binds the same object: a patch must reach the module whose code reads the name,
    and the entry's re-export alone does not. Yields the new object, as mock.patch.object does."""
    new = args[0] if args else mock.MagicMock(**kwargs)
    old = getattr(cc, name)
    modules = [cc] + [
        module
        for key, module in sorted(sys.modules.items())
        if key.startswith("cichecks.") and getattr(module, name, _UNSET) is old
    ]
    with contextlib.ExitStack() as stack:
        for module in modules:
            stack.enter_context(mock.patch.object(module, name, new))
        yield new
