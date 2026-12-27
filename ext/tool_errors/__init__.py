"""Put a failed tool call in one of six groups and write the short, fixed text the model sees.

The groups are login, rate_limited, bad_input, no_data, unavailable and internal. A failure arrives either as text (upstream answers "Error ...: ..."
instead of raising) or as an exception that reached the tool-call override. classify_text() and
classify_exception() pick the group with one ordered table (_TABLE); client_text() gives the fixed text for
the client, source_phrase() the short phrase for a status report's sources, and redact() the one-line form of an
original text for the server log.

An HTTP status picks the group before any word does: the status of the answer an exception carries
(`response.status_code`), else the first "API Error NNN", "client error (NNN)" or "HTTP NNN" of the text,
which the library writes in front of whatever Garmin's answer says. 400 is bad_input, 401 login, 403 and 5xx
unavailable, 404 no_data, 427 and 429 rate_limited, any other 4xx internal. Only a failure without a status
is read by its words, so a 500 whose body says "Unauthorized" is not a login failure, and a 400 whose body
says "rate limit" does not pause the worker for hours.

Caller values echoed in error texts (an id, a date, a tool name) never pick the group: they are blanked out of
the copy the table reads, and texts this repository or upstream wrote for bad arguments are recognised by how they
start. An exception only gets the full table when the failure started in Garmin, the network, a timeout or
this repository's own known failures (KnownFailure); any other exception is a bug in the server and is internal,
whatever its message says, unless it carries the Garmin login text.

Standard library only (plus text_hygiene from this folder); imports on Python 3.10. Nothing here raises on any
input, except client_text() on a programming error: an unknown group, or INTERNAL without a ref from new_ref().
No logging, no I/O.
"""

import contextlib as contextlib
import itertools as itertools
import json as json
import re as re
import secrets as secrets
import threading as threading

import text_hygiene as text_hygiene

from tool_errors.texts import (
    _clean_detail as _clean_detail,
    _CLIENT_TEXTS as _CLIENT_TEXTS,
    _cut_detail as _cut_detail,
    _field as _field,
    _FIELD_JUNK_RE as _FIELD_JUNK_RE,
    _first_errors as _first_errors,
    _INTERNAL_PHRASE as _INTERNAL_PHRASE,
    _KEY_MODE_TEXTS as _KEY_MODE_TEXTS,
    _LOCAL as _LOCAL,
    _LOCAL_LOGIN_TEXTS as _LOCAL_LOGIN_TEXTS,
    _OTHER_PROBLEM as _OTHER_PROBLEM,
    _PROBLEM_WORDS as _PROBLEM_WORDS,
    _REF_RE as _REF_RE,
    _safe_str as _safe_str,
    _SLEEP_SUMMARY_MAX as _SLEEP_SUMMARY_MAX,
    _SOURCE_PHRASES as _SOURCE_PHRASES,
    _SPACE_RUN_RE as _SPACE_RUN_RE,
    _START as _START,
    _START_TEXT as _START_TEXT,
    _TODAY_RE as _TODAY_RE,
    _type_name as _type_name,
    _WRITE_TEXTS as _WRITE_TEXTS,
    BAD_INPUT as BAD_INPUT,
    bad_input_text as bad_input_text,
    BOTH_DATES_DETAIL as BOTH_DATES_DETAIL,
    client_text as client_text,
    DATE_DETAIL as DATE_DETAIL,
    DETAIL_MAX as DETAIL_MAX,
    DETAIL_UNKNOWN_TOOL as DETAIL_UNKNOWN_TOOL,
    ECHO_FAILURE_PREFIXES as ECHO_FAILURE_PREFIXES,
    FAILURE_RE as FAILURE_RE,
    GARMIN_400_DETAIL as GARMIN_400_DETAIL,
    GENERIC_DETAIL as GENERIC_DETAIL,
    GROUP_PHRASE as GROUP_PHRASE,
    GROUPS as GROUPS,
    INTERNAL as INTERNAL,
    is_empty_sleep_summary as is_empty_sleep_summary,
    IS_ERROR as IS_ERROR,
    LIMIT_DETAIL as LIMIT_DETAIL,
    LOGIN as LOGIN,
    new_ref as new_ref,
    NO_DATA as NO_DATA,
    NO_SLEEP_LOG as NO_SLEEP_LOG,
    NO_SLEEP_TEXT as NO_SLEEP_TEXT,
    NUMBER_DETAIL as NUMBER_DETAIL,
    ORDER_DETAIL as ORDER_DETAIL,
    PLAIN_FAILURE_PREFIXES as PLAIN_FAILURE_PREFIXES,
    RANGE_DETAIL as RANGE_DETAIL,
    RANGE_MAX_DETAIL as RANGE_MAX_DETAIL,
    RANGE_VALUE_DETAIL as RANGE_VALUE_DETAIL,
    RATE_LIMITED as RATE_LIMITED,
    source_phrase as source_phrase,
    TEXT_FORMAT_DETAIL as TEXT_FORMAT_DETAIL,
    UNAVAILABLE as UNAVAILABLE,
    UPSTREAM_HINTS as UPSTREAM_HINTS,
    local_time_zone_text as local_time_zone_text,
    use_local_texts as use_local_texts,
    use_start_text as use_start_text,
    validation_detail as validation_detail,
    write_client_text as write_client_text,
    WRITE_SUFFIX as WRITE_SUFFIX,
)
from tool_errors.classify import (
    _ANCHORED as _ANCHORED,
    _anchored as _anchored,
    _attr as _attr,
    _chain as _chain,
    _CHAIN_MAX as _CHAIN_MAX,
    _eligible as _eligible,
    _GARMIN_MODULES as _GARMIN_MODULES,
    _HINTS_RE as _HINTS_RE,
    _I as _I,
    _int_echo_failure as _int_echo_failure,
    _INT_FAILURE_WORDS as _INT_FAILURE_WORDS,
    _is_wrapper as _is_wrapper,
    _L1 as _L1,
    _LINK_TEXT_MAX as _LINK_TEXT_MAX,
    _long_id_echo as _long_id_echo,
    _LONG_ID_RE as _LONG_ID_RE,
    _message as _message,
    _mro as _mro,
    _named as _named,
    _prepare as _prepare,
    _QUOTED_ECHO_RE as _QUOTED_ECHO_RE,
    _response_status as _response_status,
    _status_group as _status_group,
    _STATUS_TEXT_RE as _STATUS_TEXT_RE,
    _TABLE as _TABLE,
    _table as _table,
    _TAIL_ECHO_RE as _TAIL_ECHO_RE,
    _TEXT_MAX as _TEXT_MAX,
    _text_status as _text_status,
    _UNKNOWN_TOOL_START_RE as _UNKNOWN_TOOL_START_RE,
    _validation_errors as _validation_errors,
    _with_number as _with_number,
    classify_exception as classify_exception,
    classify_text as classify_text,
    is_failure_text as is_failure_text,
    KnownFailure as KnownFailure,
    mask_echoes as mask_echoes,
)
from tool_errors.redaction import (
    _AND as _AND,
    _CUT_STOPS as _CUT_STOPS,
    _ELLIPSIS as _ELLIPSIS,
    _FIELD_NAME_RE as _FIELD_NAME_RE,
    _hide_literals as _hide_literals,
    _hide_open_quote as _hide_open_quote,
    _KEEP_AFTER as _KEEP_AFTER,
    _KEEP_BEFORE_RE as _KEEP_BEFORE_RE,
    _LONG_NUMBER_RE as _LONG_NUMBER_RE,
    _QUOTED_RE as _QUOTED_RE,
    _REDACT as _REDACT,
    _redact_secrets as _redact_secrets,
    _restore_secrets as _restore_secrets,
    _SCOPED as _SCOPED,
    _SECRET_MIN as _SECRET_MIN,
    _SECRETS_LOCK as _SECRETS_LOCK,
    _SPACES_RE as _SPACES_RE,
    has_secrets as has_secrets,
    redact as redact,
    redact_internal as redact_internal,
    register_secret as register_secret,
    registered_secrets as registered_secrets,
    secret_scope as secret_scope,
)
