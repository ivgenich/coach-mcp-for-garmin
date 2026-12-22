"""The dates sharp pain, or a check-in's chest_fever_aches, was logged for (1.4.5), so the doctor sentence holds for
the whole date.

log_feedback and log_checkin keep one record per session or date, and a correction overwrites it: after "pain 0" the
record no longer says that sharp pain was logged earlier that day, and a check-in corrected to "none" no longer says
that it had symptoms. A mark beside the records says so. Both plan and
check-in stores have the three methods below (MemoryMarks, PgMarks), over the one meta table they share, so what one
tool stored holds in the other's answers too.

A mark is one row of history.meta (in a local install the local file's meta table): the key
"red_flag:<date>:<source>:<account>" and as its value the day it was last reported. <source> is one of
SOURCES, <account> the first 32 characters of the account fingerprint. It holds two dates and which kind of record,
never the pain, its place or a word. A check-in has two sources, one per kind of red flag (KIND_PAIN, KIND_SYMPTOMS), so
a day can hold both and the answer names the right one. No migration: the table is there in every version with a store, and an older
build never reads these keys.

red_flag_held(account, day) gives the kinds with a mark for `day` or reported on `day`: sharp pain logged this morning
for yesterday's session still counts today. Removing a record (clear, clear_all) removes its own marks and no
other record's. A mark is deleted MARK_DAYS after its date and its report, on the next mark, and by both stores' retention().
No daily rule reads a mark: level, flags and recommendation never change with one.
"""

from __future__ import annotations

import datetime as dt
import logging
from typing import Any, ClassVar, Dict, Iterable, List, Mapping, Optional, Tuple

PREFIX = "red_flag:"
SOURCE_SESSION = "s"  # log_feedback for a plan session
SOURCE_DATE = "d"  # log_feedback by date
SOURCE_CHECKIN = "c"  # log_checkin's sharp pain
SOURCE_SYMPTOMS = "y"  # log_checkin's chest_fever_aches
SOURCES = (SOURCE_SESSION, SOURCE_DATE, SOURCE_CHECKIN, SOURCE_SYMPTOMS)
CHECKIN_SOURCES = (SOURCE_CHECKIN, SOURCE_SYMPTOMS)  # both belong to one check-in: its clear removes both
KIND_PAIN = "pain"
KIND_SYMPTOMS = "symptoms"
Kinds = Tuple[str, ...]  # () or some of KINDS, in this order
KINDS: Kinds = (KIND_PAIN, KIND_SYMPTOMS)
MARK_DAYS = 3  # the tools take yesterday and today only; a day more for the time zones and one to spare
_ACCOUNT_CHARS = 32
_LEN = len(PREFIX) + 10 + 1 + 1 + 1 + _ACCOUNT_CHARS


def _account(account_fp: Any) -> str:
    if not isinstance(account_fp, str) or len(account_fp) != 64 or not all(c in "0123456789abcdef" for c in account_fp):
        raise ValueError("red flag days: an account fingerprint is 64 hex characters")
    return account_fp[:_ACCOUNT_CHARS]


def _day(value: Any) -> str:
    if not isinstance(value, dt.date) or isinstance(value, dt.datetime):
        raise ValueError("red flag days: a day must be a date")
    return value.isoformat()


def key(account_fp: Any, source: str, day: Any) -> str:
    """The meta key of one mark."""
    if source not in SOURCES:
        raise ValueError("red flag days: unknown source")
    return f"{PREFIX}{_day(day)}:{source}:{_account(account_fp)}"


def _parts(mark: str) -> Optional[Tuple[str, str, str]]:
    """(date, source, account) of a mark's key, or None for any other key of the meta table."""
    if not mark.startswith(PREFIX) or len(mark) != _LEN:
        return None
    day, source, account = mark[len(PREFIX) :].split(":", 2)
    return (day, source, account) if source in SOURCES else None


def _in_order(kinds: Iterable[str]) -> Kinds:
    found = set(kinds)
    return tuple(kind for kind in KINDS if kind in found)


def _kind(source: str) -> str:
    return KIND_SYMPTOMS if source == SOURCE_SYMPTOMS else KIND_PAIN


def held(marks: Dict[str, str], account_fp: Any, day: Any) -> Kinds:
    """The kinds of this account's `marks` (meta keys and values) that are for `day` or were reported on `day`."""
    account, when = _account(account_fp), _day(day)
    kinds = []
    for mark, reported in marks.items():
        parts = _parts(mark)
        if parts is not None and parts[2] == account and when in (parts[0], reported):
            kinds.append(_kind(parts[1]))
    return _in_order(kinds)


def _old(marks: Dict[str, str], today: Any) -> List[str]:
    """The keys of the marks whose date and report are both more than MARK_DAYS before `today`."""
    first = _day(today - dt.timedelta(days=MARK_DAYS))
    return [k for k, reported in marks.items() if (p := _parts(k)) is not None and max(p[0], reported) < first]


class MemoryMarks:
    """The marks in a memory store's meta dict (tests, evals) or the local file's (local_db)."""

    _lock: Any
    meta: Dict[str, str]

    def mark_red_flag(self, account_fp: Any, source: str, day: Any, reported: Any) -> None:
        """Remember that the source's red flag was logged for `day`, last reported on `reported`; old marks go."""
        k, when = key(account_fp, source, day), _day(reported)
        with self._lock:
            self.meta[k] = max(when, self.meta.get(k, when))
            self._prune_red_flags(reported)

    def red_flag_held(self, account_fp: Any, day: Any) -> Kinds:
        with self._lock:
            return held(self.meta, account_fp, day)

    def clear_red_flag(self, account_fp: Any, source: str, day: Any = None) -> None:
        """Forget the account's marks of one source: `day`'s, or every one without a day."""
        one = key(account_fp, source, day) if day is not None else None
        account = _account(account_fp)
        with self._lock:
            for k in [k for k in self.meta if (p := _parts(k)) is not None and p[1:] == (source, account)]:
                if one is None or k == one:
                    del self.meta[k]

    def _prune_red_flags(self, today: Any) -> None:
        """Delete the old marks of every account (retention)."""
        with self._lock:
            for k in _old(self.meta, today):
                del self.meta[k]


class PgMarks:
    """The marks in history.meta, for a pg_store.PgStore (transaction(), _rows() and SCHEMA are its)."""

    SCHEMA: ClassVar[Any]
    transaction: Any
    _rows: Any

    def _marks(self, c: Any) -> Dict[str, str]:
        rows = self._rows(c, f"SELECT key, value FROM {self.SCHEMA}.meta WHERE starts_with(key, %s)", (PREFIX,))
        return {str(k): str(v) for k, v in rows}

    def _drop(self, c: Any, keys: List[str]) -> None:
        if keys:
            self._rows(c, f"DELETE FROM {self.SCHEMA}.meta WHERE key = ANY(%s)", (keys,))

    def mark_red_flag(self, account_fp: Any, source: str, day: Any, reported: Any) -> None:
        k, when = key(account_fp, source, day), _day(reported)
        with self.transaction() as c:
            self._rows(
                c,
                f"INSERT INTO {self.SCHEMA}.meta AS m (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE "
                'SET value = greatest(m.value COLLATE "C", EXCLUDED.value), updated_at = now()',
                (k, when),
            )
            self._prune_red_flags(c, reported)

    def red_flag_held(self, account_fp: Any, day: Any) -> Kinds:
        with self.transaction() as c:
            return held(self._marks(c), account_fp, day)

    def clear_red_flag(self, account_fp: Any, source: str, day: Any = None) -> None:
        one = key(account_fp, source, day) if day is not None else None
        account = _account(account_fp)
        with self.transaction() as c:
            keys = [k for k in self._marks(c) if (p := _parts(k)) is not None and p[1:] == (source, account)]
            self._drop(c, [k for k in keys if one is None or k == one])

    def _prune_red_flags(self, c: Any, today: Any) -> None:
        """Delete the old marks of every account (retention), in the caller's transaction."""
        self._drop(c, _old(self._marks(c), today))


def _recent(day: dt.date, today: dt.date) -> bool:
    """The dates a record of which still counts today: yesterday and later, as the tools' date and the pain cap."""
    return day >= today - dt.timedelta(days=1)


def holds_for(store: Any, account_fp: str, day: dt.date, today: dt.date, log: logging.Logger) -> Kinds:
    """The kinds with a mark of any record for `today` or reported today, or for `day` when that is yesterday or
    later (an older session corrected now is not today's red flag). A failure is one log line and ()."""
    read = getattr(store, "red_flag_held", None)
    if read is None:
        return ()
    try:
        found = tuple(read(account_fp, today))
        return _in_order(found + tuple(read(account_fp, day)) if day != today and _recent(day, today) else found)
    except Exception as exc:  # noqa: BLE001 - the record is stored; the answer never fails for the mark
        log.warning("red flag days: the marks could not be read (%s)", type(exc).__name__)
        return ()


def _says(record: Optional[Mapping[str, Any]], kind: str) -> bool:
    """Whether a stored record, or a call's own values, says this kind of red flag."""
    if record is None:
        return False
    return record.get("sharp") is True if kind == KIND_PAIN else record.get("symptoms") == "chest_fever_aches"


def holds_after(
    store: Any,
    account_fp: str,
    source: str,
    day: dt.date,
    today: dt.date,
    given: Mapping[str, Any],
    old: Optional[Mapping[str, Any]],
    new: Mapping[str, Any],
    log: logging.Logger,
) -> Kinds:
    """After a call stored the record `new` of `day` over `old`: mark the date for each kind of red flag either one
    says, and give the kinds the doctor sentence holds for in this call's answer. A kind holds when the call itself
    reports it (`given`: its values), when either record of yesterday or later says so, or when a mark of any
    tool is for `day` or was reported today. An older session's stored sharp pain that is not reported again does
    not hold. `source` is the record's; a check-in's symptoms are marked as SOURCE_SYMPTOMS.

    Best effort: the record is already stored, so a mark that cannot be written or read is one log line (the class
    name only), and the two records and the call decide."""
    holds = []
    mark = getattr(store, "mark_red_flag", None)
    for kind in KINDS:
        reported = _says(given, kind) and _says(new, kind)
        if not (reported or ((_says(old, kind) or _says(new, kind)) and _recent(day, today))):
            continue
        holds.append(kind)
        if mark is None:
            continue
        try:
            at = SOURCE_SYMPTOMS if kind == KIND_SYMPTOMS else source
            mark(account_fp, at, day, today if reported else min(day, today))
        except Exception as exc:  # noqa: BLE001 - the record is stored; the answer never fails for the mark
            log.warning("red flag days: the mark could not be written (%s)", type(exc).__name__)
    return _in_order(tuple(holds) + holds_for(store, account_fp, day, today, log))


def forget(store: Any, account_fp: str, sources: Iterable[str], day: Optional[dt.date] = None) -> None:
    """The athlete removed a record (`day`'s, or every one of `sources` without a day): its marks go too. A store's
    failure is the caller's, as the removal's own."""
    clear = getattr(store, "clear_red_flag", None)
    if clear is not None:
        for source in sources:
            clear(account_fp, source, day)
