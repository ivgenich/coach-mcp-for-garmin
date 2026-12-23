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

A call refused because a value is missing or cannot be stored marks the day too (hold_refused, 1.4.6): the flag was
told, only the record could not be made. Its marks have sources of their own (REFUSED), since no record holds them: the
clear of the same tool for that date removes them, and never the mark of a stored plan session.

red_flag_held(account, day) gives the kinds with a mark reported on `day`, whatever date it is for: sharp pain logged
this morning for yesterday's session holds today, and the hold ends when the day ends (a session of tomorrow done
today holds nothing tomorrow). Removing a record (clear, clear_all) removes its own marks, with those of the same
tool's refused calls, and no other record's. A mark is deleted MARK_DAYS after its date and its report, on the next mark, and by both stores' retention().
Since 1.4.6 a hold decides get_daily_status' level, recommendation and caps of that day (daily_status' apply_red_flag);
no flag and no other day's answer reads a mark.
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
REFUSED_FEEDBACK = "r"  # a refused log_feedback call's sharp pain (1.4.6), of either form
REFUSED_CHECKIN = "p"  # a refused log_checkin call's sharp pain
REFUSED_SYMPTOMS = "t"  # and its chest_fever_aches
# What a clear removes. log_feedback's (by date) never takes a stored plan session's mark: that record has no clear.
FEEDBACK_SOURCES = (SOURCE_DATE, REFUSED_FEEDBACK)
CHECKIN_SOURCES = (SOURCE_CHECKIN, SOURCE_SYMPTOMS, REFUSED_CHECKIN, REFUSED_SYMPTOMS)
SOURCES = (SOURCE_SESSION, *FEEDBACK_SOURCES, *CHECKIN_SOURCES)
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
    return KIND_SYMPTOMS if source in (SOURCE_SYMPTOMS, REFUSED_SYMPTOMS) else KIND_PAIN


def held(marks: Dict[str, str], account_fp: Any, day: Any) -> Kinds:
    """The kinds of this account's `marks` (meta keys and values) that were last reported on `day`."""
    account, when = _account(account_fp), _day(day)
    kinds = []
    for mark, reported in marks.items():
        parts = _parts(mark)
        if parts is not None and parts[2] == account and reported == when:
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


def holds_for(store: Any, account_fp: str, today: dt.date, log: logging.Logger) -> Optional[Kinds]:
    """The kinds with a mark of any record reported today (() when there is none), or None when the marks could not be
    read, with one log line."""
    read = getattr(store, "red_flag_held", None)
    if read is None:
        return ()
    try:
        return _in_order(read(account_fp, today))
    except Exception as exc:  # noqa: BLE001 - the record is stored; the answer never fails for the mark
        log.warning("red flag days: the marks could not be read (%s)", type(exc).__name__)
        return None


def logged_today(record: Mapping[str, Any], today: dt.date, zone: dt.tzinfo) -> bool:
    """Whether a stored plan session's feedback was first logged today: its session can be yesterday's or tomorrow's."""
    at = record.get("created_at")
    return isinstance(at, dt.datetime) and at.astimezone(zone).date() == today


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
    old_today: bool,
    log: logging.Logger,
) -> Kinds:
    """After a call stored the record `new` of `day` over `old`: mark the date for each kind of red flag logged today,
    and give the kinds the doctor sentence holds for in this call's answer. A kind holds when the call itself
    reports it (`given`: its values), when the record it replaced was logged today (`old_today`) and says so, or when a mark of any
    tool was reported today. An earlier day's record that the call corrects or keeps does not hold: the hold ended
    with its day. `source` is the record's; a check-in's symptoms are marked as SOURCE_SYMPTOMS.

    Best effort: the record is already stored, so a mark that cannot be written or read is one log line (the class
    name only), and the old record and the call decide."""
    holds = []
    mark = getattr(store, "mark_red_flag", None)
    for kind in KINDS:
        if not ((_says(given, kind) and _says(new, kind)) or (old_today and _says(old, kind))):
            continue
        holds.append(kind)
        if mark is None:
            continue
        try:
            mark(account_fp, SOURCE_SYMPTOMS if kind == KIND_SYMPTOMS else source, day, today)
        except Exception as exc:  # noqa: BLE001 - the record is stored; the answer never fails for the mark
            log.warning("red flag days: the mark could not be written (%s)", type(exc).__name__)
    return _in_order((*holds, *(holds_for(store, account_fp, today, log) or ())))


# What a refused log_feedback or log_checkin call that told a red flag says (hold_refused's True and False). "Nothing was
# stored" is tool_answers.not_stored's word too, so it adds no second one. They are part of the refusal's detail, which has
# room for 200 characters: the server drops what follows an "Invalid input" text (tool_errors.classify_text).
NOT_STORED = "nothing was stored"
NOT_STORED_HELD = "nothing was stored but the red flag, which holds today"


def hold_refused(
    store: Any,
    account_fp: str,
    source: str,
    day: dt.date,
    today: dt.date,
    given: Mapping[str, Any],
    log: logging.Logger,
) -> bool:
    """Mark the red flags told in a call that is refused because its values make no whole record (sharp pain with no
    effort, say) or cannot be stored (pain 11), so the day is not green while the model asks for the rest (1.4.6).
    `source` is REFUSED_FEEDBACK or REFUSED_CHECKIN. A `day` that no clear takes (a plan session of tomorrow, or of
    longer ago than yesterday) is marked as today. False when no mark was written: none was told, "pain 0" stands
    beside it, or the store failed (one log line)."""
    if not today - dt.timedelta(days=1) <= day <= today:
        day = today
    kinds = [k for k in KINDS if _says(given, k) and not (k == KIND_PAIN and given.get("pain") == 0)]
    try:
        for kind in kinds:
            store.mark_red_flag(account_fp, REFUSED_SYMPTOMS if kind == KIND_SYMPTOMS else source, day, today)
    except Exception as exc:  # noqa: BLE001 - the refusal is answered all the same, and says what is stored
        log.warning("red flag days: the mark could not be written (%s)", type(exc).__name__)
        return False
    return bool(kinds)


def forget(store: Any, account_fp: str, sources: Iterable[str], day: Optional[dt.date] = None) -> None:
    """The athlete removed a record (`day`'s, or every one of `sources` without a day): its marks go too. A store's
    failure is the caller's, as the removal's own."""
    clear = getattr(store, "clear_red_flag", None)
    if clear is not None:
        for source in sources:
            clear(account_fp, source, day)
