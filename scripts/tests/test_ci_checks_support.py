"""Shared helpers of the tests of scripts/ci-checks.py (test_ci_checks*.py): the loader and the paths."""

from __future__ import annotations

import importlib.util
import os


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
