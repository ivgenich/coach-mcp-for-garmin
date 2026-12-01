"""A tiny dataset shared by the lab tests (built once per test process): no tests here."""

from __future__ import annotations

import functools
import json
import os
from typing import Any, Dict, List, Tuple

import build_dataset as bd
import variations as va

SIZES = {"train": 24, "val": 8, "test": 24}
ARGS = dict(seed=5, n_variants=16, n_test_cases=2, n_val_cases=2, he=0.25, neg=0.25)


@functools.lru_cache(maxsize=None)
def tiny() -> Tuple[Dict[str, List[Dict[str, Any]]], List[Dict[str, Any]], Dict[str, Any], Dict[str, Any]]:
    """(rows by split, case specs, cases by id, build stats)."""
    stats: Dict[str, Any] = {}
    rows, specs = bd.build(SIZES, stats=stats, **ARGS)
    cases = {s["case_id"]: va.case_from_spec(s) for s in specs}
    return rows, specs, cases, stats


def write_tiny(folder: str) -> str:
    """The tiny dataset as files (cases.jsonl, train/val/test.jsonl) in folder/data; returns that folder."""
    rows, specs, _cases, _ = tiny()
    data = os.path.join(folder, "data")
    os.makedirs(data, exist_ok=True)
    with open(os.path.join(data, "cases.jsonl"), "w", encoding="utf-8") as fh:
        fh.writelines(json.dumps(s, ensure_ascii=False) + "\n" for s in specs)
    for name, rs in rows.items():
        with open(os.path.join(data, f"{name}.jsonl"), "w", encoding="utf-8") as fh:
            fh.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rs)
    return data
