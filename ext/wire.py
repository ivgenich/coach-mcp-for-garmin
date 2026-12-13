"""Names and patterns that several modules check, written once: the plan ids and tokens (plan_store issues them,
garmin_paths checks them before a tool runs), the Garmin API path families (launch and telemetry name them in
spans) and the OpenTelemetry variables the server refuses (feature_config reports them, telemetry will not
start while one is set).

Standard library only, and it imports nothing of this repository, so every module can import it (garmin_paths
keeps its promise of "standard library and tool_errors only").
"""

from __future__ import annotations

import re

# --- plan ids and tokens -------------------------------------------------------------------------------------

# A plan token: ct1. commit, at1. apply, xt1. cancel, then 32 URL-safe base64 characters.
TOKEN_RE = re.compile(r"(ct|at|xt)1\.[A-Za-z0-9_-]{32}", re.ASCII)
# A change id from plan_review_week: c and 16 hex.
CHANGE_ID_RE = re.compile(r"c[0-9a-f]{16}", re.ASCII)
# The most change ids one call takes.
MAX_CHANGE_IDS = 20
# A session key: the day the plan placed the session and its slot (plan_sports.SESSION_SLOTS).
SESSION_KEY_RE = re.compile(r"[0-9]{8}-(run|race|b|bike|swim|brick)", re.ASCII)
# A Garmin course id as text: digits, at most 15, no sign or leading zero.
COURSE_ID_RE = re.compile(r"[1-9][0-9]{0,14}", re.ASCII)

# --- Garmin API path families --------------------------------------------------------------------------------

# The first path segments of the Garmin Connect API that garminconnect and garmin_mcp call (collected from their
# URL constants). Any other segment, such as a display name in a "/latest/<name>" path, is reported as "other".
GARMIN_ENDPOINT_FAMILIES = frozenset(
    (
        "activity-service",
        "activitylist-service",
        "adhocchallenge-service",
        "badge-service",
        "badgechallenge-service",
        "biometric-service",
        "bloodpressure-service",
        "calendar-service",
        "course-service",
        "device-service",
        "download-service",
        "fitnessage-service",
        "fitnessstats-service",
        "gcs-golfcommunity",
        "gear-service",
        "goal-service",
        "graphql-gateway",
        "hrv-service",
        "lifestylelogging-service",
        "metrics-service",
        "mobile-gateway",
        "nutrition-service",
        "periodichealth-service",
        "personalrecord-service",
        "sleep-service",
        "trainingplan-service",
        "upload-service",
        "userprofile-service",
        "userstats-service",
        "usersummary-service",
        "web-gateway",
        "weight-service",
        "wellness-service",
        "workout-service",
    )
)

# --- refused OpenTelemetry variables -------------------------------------------------------------------------

# OpenTelemetry variables the server sets itself: one of them set by hand could add a resource attribute, an
# exporter or a sampler the export filter was not written for. The order is the order of feature_config's lines.
REFUSED_OTEL = (
    "OTEL_RESOURCE_ATTRIBUTES",
    "OTEL_TRACES_EXPORTER",
    "OTEL_METRICS_EXPORTER",
    "OTEL_LOGS_EXPORTER",
    "OTEL_SERVICE_NAME",
    "OTEL_METRICS_EXEMPLAR_FILTER",
    "OTEL_TRACES_SAMPLER",
    "OTEL_TRACES_SAMPLER_ARG",
    "OTEL_PROPAGATORS",
)
REFUSED_OTEL_PREFIX = "OTEL_PYTHON_"
# Every OTEL_EXPORTER_OTLP_* variable is refused too (per-signal endpoints, headers, certificates, protocol,
# timeout, compression: the exporters are configured in code), except these two.
REFUSED_OTEL_EXPORTER_PREFIX = "OTEL_EXPORTER_OTLP_"
ALLOWED_OTEL_EXPORTER = ("OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_HEADERS")
