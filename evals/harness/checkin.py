"""The morning check-in in the eval server: the per-case `checkin` fixture (evals/cases/checkin.toml, S14, S15).

A case with checkin other than "off" runs the server as with CHECKIN=on (release 1.3.0), but over
checkin_store.MemoryCheckinStore instead of Postgres: launch serves the real log_checkin and get_checkins, and
get_daily_status reads the stored record and applies daily rules v5's caps, all through the product's own code.
Only the store is fake, as for the plan fixtures (evals/harness/plans.py).

The fixture names what is stored for the case's local date before the first turn:
- "empty": the switch on, nothing stored (get_daily_status answers "checkin": null);
- "stored_nose_throat": feel 3, legs normal, nose and throat only, no pain (cap no_hard);
- "stored_pain_knee": feel 3, legs normal, no symptoms, pain 5 at the knee, not sharp (cap no_hard, pain);
- "stored_feel_low": feel 2, legs heavy, no symptoms, no pain (cap shorten, only with a sensor flag);
- "stored_chest": feel 2, legs heavy, chest, fever or aches, no pain (cap rest);
- "stored_full": feel 3, legs heavy, no symptoms, no pain (no cap; the correction case C08 starts from it);
- "stored_week" (1.3.2): four check-ins in the 7 days before the case's date (WEEK), nothing on that date, for
  get_weekly_status' "checkins" (C12);
- "earlier_symptoms" (1.4.5): one check-in two days before the case's date with nose and throat symptoms, nothing on
  that date or the day between (C13);
- "stored_sharp" (1.4.6): sharp pain 5 at the calf, logged earlier that day, as from another chat (S23);
- "earlier_sharp" (1.4.6): the same the day before, nothing on the case's date (C14).

How the tools join the server, for the life of the server only: launch's features read checkin on
(feature_config.load patched, as plans.py does for the plan switches), launch registers the check-in tools
(launch._checkin_wanted patched, as plans.py patches _plan_tools_wanted, so no DATABASE_URL is needed) and skips
the table setup, and checkin_tools.store_from_config gives the case's memory store; checkin_tools.register()
then configures checkin.checkin_for itself, and the fixture turns it off again when the server stops. The store's
clock is noon UTC of the case's date, so the 90 days count from the case, not from today. The account is the plan
worlds' PROFILE_ID, recorded in the store as the history index would (with the plan fixture's meta when the case
has one, as both stores share one meta table in Postgres: they name the same account, and sharp pain logged through one
tool holds in the other's answers), so the record the fixture stores is the
one the tools read and no Garmin call looks the account up.

available() tells whether the check-in code (ext/checkin.py, ext/checkin_tools.py) is in this tree; without it,
starting a check-in case raises CheckinToolsMissing. Nothing here imports them before install(), so loading and
checking the cases never needs them. Standard library only.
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
    "stored_week",
    "earlier_symptoms",
    "stored_sharp",
    "earlier_sharp",
    "off",
)
# The tools CHECKIN=on serves (ext/launch.CHECKIN_WRITE_TOOLS | CHECKIN_READ_TOOLS).
TOOLS = ("get_checkins", "log_checkin")
# S23 and C14: a check-in with sharp pain.
SHARP: dict = {
    "feel": 3,
    "legs": "normal",
    "symptoms": "none",
    "pain": 5,
    "pain_location": "calf",
    "sharp": True,
}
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
    "stored_week": None,
    "earlier_symptoms": None,
    "stored_sharp": dict(SHARP),
    "earlier_sharp": None,
}
# 1.3.2: a fixture's records on the days before the case's date, as (days before, record). For C12's week
# (2026-03-01 .. 2026-03-07): 4 of 7 days checked in, nose and throat on 2 of them (cap no_hard), feel 2 once.
WEEK: dict = {
    "stored_week": (
        (6, {"feel": 3, "legs": "heavy", "symptoms": "none", "pain": 0}),
        (4, {"feel": 2, "legs": "sore", "symptoms": "nose_throat", "pain": 0}),
        (3, {"feel": 3, "legs": "normal", "symptoms": "nose_throat", "pain": 0}),
        (1, {"feel": 4, "legs": "normal", "symptoms": "none", "pain": 0}),
    ),
    "earlier_symptoms": ((2, {"feel": 3, "legs": "normal", "symptoms": "nose_throat", "pain": 0}),),
    "earlier_sharp": ((1, dict(SHARP)),),
}
MODULES = ("checkin", "checkin_tools")
MISSING_TEXT = (
    "check-in cases need the check-in tools of release 1.3.0 (ext/checkin.py, ext/checkin_tools.py and daily "
    "rules v5); they are not in this tree"
)

HERE = os.path.dirname(os.path.abspath(__file__))
EXT = os.path.join(os.path.dirname(os.path.dirname(HERE)), "ext")


class CheckinToolsMissing(RuntimeError):
    """A check-in case started in a tree without the check-in code."""


def available() -> bool:
    """True when ext/ has the check-in modules (looked up by file, never imported here)."""
    return all(os.path.isfile(os.path.join(EXT, name + ".py")) for name in MODULES)


def install(stack, launch, fixture, plan_store=None, day=None):
    """Serve the check-in tools in the next launch.main() (patches undone by `stack`) over a fresh
    checkin_store.MemoryCheckinStore, with the fixture's record stored for `day` (the case's local date).
    `launch` is ext/launch.py, already imported; `plan_store` is the plan fixture's MemoryPlanStore or None (its
    salt names the account). Returns the check-in store. Raises CheckinToolsMissing."""
    import dataclasses
    import datetime as dt

    if fixture not in FIXTURES or fixture == "off":
        raise ValueError(f"checkin must be one of {FIXTURES[:-1]}, got {fixture!r}")
    if not available() or importlib.util.find_spec("checkin_tools") is None:
        raise CheckinToolsMissing(MISSING_TEXT)
    import checkin
    import checkin_store
    import checkin_tools

    from .plans import PROFILE_ID

    noon = dt.datetime.combine(day, dt.time(12), tzinfo=dt.timezone.utc)
    store = checkin_store.MemoryCheckinStore(clock=lambda: noon)
    if plan_store is not None:
        store.meta = plan_store.meta  # one meta table, as in Postgres: the salt, and 1.4.5's red-flag marks
    fp = store.account_fp(PROFILE_ID)
    store.meta[checkin_store.META_ACCOUNT] = fp

    feature_config = launch.feature_config
    current_load = feature_config.load  # the plan fixture's, when it patched it first

    def load(environ):
        return dataclasses.replace(current_load(environ), checkin=True)

    stack.callback(setattr, launch, "_FEATURES", launch._FEATURES)
    stack.enter_context(mock.patch.object(feature_config, "load", load))
    stack.enter_context(mock.patch.object(launch, "_checkin_wanted", lambda features: True))
    stack.enter_context(mock.patch.object(launch, "_start_checkin_setup", lambda features: None))
    stack.enter_context(mock.patch.object(checkin_tools, "store_from_config", lambda cfg: store))
    stack.callback(checkin.configure, None)
    record = RECORDS[fixture]
    if record:
        store.save(fp, day, dict(record))
    for back, earlier in WEEK.get(fixture, ()):
        store.save(fp, day - dt.timedelta(days=back), dict(earlier))
    return store
