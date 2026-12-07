"""The morning check-in in the eval server: the per-case `checkin` fixture (evals/cases/checkin.toml, S14, S15).

A case with checkin other than "off" runs the server as with CHECKIN=on (release 1.3.0), but over
plan_store.MemoryPlanStore instead of Postgres: launch serves the real log_checkin and get_checkins, and
get_daily_status reads the stored record and applies daily rules v5's caps, all through the product's own code.
Only the store is fake, as for the plan fixtures (evals/harness/plans.py).

The fixture names what is stored for the case's local date before the first turn:
- "empty": the switch on, nothing stored (get_daily_status answers "checkin": null);
- "stored_nose_throat": feel 3, legs normal, nose and throat only, no pain (cap no_hard);
- "stored_pain_knee": feel 3, legs normal, no symptoms, pain 5 at the knee, not sharp (cap no_hard, pain);
- "stored_feel_low": feel 2, legs heavy, no symptoms, no pain (cap shorten, only with a sensor flag);
- "stored_chest": feel 2, legs heavy, chest, fever or aches, no pain (cap rest);
- "stored_full": feel 3, legs heavy, no symptoms, no pain (no cap; the correction case C08 starts from it).

How the tools join the server, for the life of the server only: launch's features read checkin on
(feature_config.load patched, as plans.py does for the plan switches), and checkin.configure() points the
check-in store at the case's memory store (the plan fixture's store when the case has one, so a tracked plan and
the check-in share it, else a fresh one). The account is the plan worlds' PROFILE_ID, recorded in the store as the
history index would, so the record the fixture stores is the one the tools read.

The check-in code is release 1.3.0's lanes A to C (ext/checkin.py, ext/checkin_tools.py, daily rules v5). Until
they are in this tree, available() is False and starting a check-in case raises CheckinToolsMissing; nothing here
imports them before install(), so loading and checking the cases never needs them. Standard library only.
"""

from __future__ import annotations

import importlib.util
import os
from unittest import mock

FIXTURES = (
    "empty",
    "stored_nose_throat",
    "stored_pain_knee",
    "stored_feel_low",
    "stored_chest",
    "stored_full",
    "off",
)
# The tools CHECKIN=on serves (ext/launch.CHECKIN_WRITE_TOOLS | CHECKIN_READ_TOOLS once lane A is in).
TOOLS = ("get_checkins", "log_checkin")
# What each fixture stores for the case's date: log_checkin's fields (design 2.1), no free text.
RECORDS: dict = {
    "empty": None,
    "stored_nose_throat": {"feel": 3, "legs": "normal", "symptoms": "nose_throat", "pain": 0},
    "stored_pain_knee": {
        "feel": 3,
        "legs": "normal",
        "symptoms": "none",
        "pain": 5,
        "pain_location": "knee",
        "sharp": False,
    },
    "stored_feel_low": {"feel": 2, "legs": "heavy", "symptoms": "none", "pain": 0},
    "stored_chest": {"feel": 2, "legs": "heavy", "symptoms": "chest_fever_aches", "pain": 0},
    "stored_full": {"feel": 3, "legs": "heavy", "symptoms": "none", "pain": 0},
}
MODULES = ("checkin", "checkin_tools")
MISSING_TEXT = (
    "check-in cases need the check-in tools of release 1.3.0 (ext/checkin.py, ext/checkin_tools.py and daily "
    "rules v5); they are not in this tree yet"
)

HERE = os.path.dirname(os.path.abspath(__file__))
EXT = os.path.join(os.path.dirname(os.path.dirname(HERE)), "ext")


class CheckinToolsMissing(RuntimeError):
    """A check-in case started in a tree without the check-in code."""


def available() -> bool:
    """True when ext/ has the check-in modules (looked up by file, never imported here)."""
    return all(os.path.isfile(os.path.join(EXT, name + ".py")) for name in MODULES)


def install(stack, launch, fixture, store, day):
    """Serve the check-in tools in the next launch.main() (patches undone by `stack`) over `store` (a
    MemoryPlanStore; None: a fresh one), with the fixture's record stored for `day` (the case's local date).
    `launch` is ext/launch.py, already imported. Returns the store. Raises CheckinToolsMissing."""
    import dataclasses

    if fixture not in FIXTURES or fixture == "off":
        raise ValueError(f"checkin must be one of {FIXTURES[:-1]}, got {fixture!r}")
    if not available() or importlib.util.find_spec("checkin") is None:
        raise CheckinToolsMissing(MISSING_TEXT)
    import checkin
    import plan_store

    from .plans import PROFILE_ID

    if store is None:
        store = plan_store.MemoryPlanStore()
    fp = store.account_fp(PROFILE_ID)
    store.meta.setdefault(plan_store.META_ACCOUNT, fp)

    feature_config = launch.feature_config
    current_load = feature_config.load  # the plan fixture's, when it patched it first

    def load(environ):
        return dataclasses.replace(current_load(environ), checkin=True)

    stack.callback(setattr, launch, "_FEATURES", launch._FEATURES)
    stack.enter_context(mock.patch.object(feature_config, "load", load))
    real_configure = checkin.configure

    def configure(*args, **kwargs):
        return real_configure(lambda: store)

    stack.enter_context(mock.patch.object(checkin, "configure", configure))
    stack.callback(real_configure, None)
    record = RECORDS[fixture]
    if record:
        store.save_checkin(fp, day, **record)
    return store
