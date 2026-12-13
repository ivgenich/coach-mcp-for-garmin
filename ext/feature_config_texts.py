"""The fixed texts of feature_config: the --check-config error lines (ERR_*: none ever holds a value, so a
secret pasted into the wrong variable is never printed), the packages two of them look for, and the startup notes
(NOTE_*). feature_config re-exports every name."""

# --- the --check-config lines (launch.py prefixes "launch: config error: ") -------

ERR_T1 = "TRACING must be off or on (the default is off)"
ERR_T2 = (
    "TRACING=on needs OTEL_EXPORTER_OTLP_ENDPOINT: set it to your tracing service's OTLP https URL, or set TRACING=off"
)
ERR_T3 = (
    "OTEL_EXPORTER_OTLP_ENDPOINT must be an https:// URL with a host and no user info, query or fragment "
    "(http:// only for 127.0.0.1, localhost or [::1], and never on Railway, Render or Fly.io)"
)
ERR_T4 = (
    "OTEL_EXPORTER_OTLP_HEADERS must be name=value pairs separated by commas, printable ASCII, "
    "each name an HTTP header name (letters, digits and !#$%&'*+-.^_`|~), "
    "at most 2048 characters (the value is not shown)"
)
ERR_T5 = "{name} is set by this server itself and cannot be changed: delete the variable (see docs/tracing.md)"
ERR_T6 = "OTEL_SDK_DISABLED must be true or false; with TRACING=on, true keeps tracing off"
ERR_H1 = "HISTORY_SEARCH must be off or on (the default is off)"
ERR_H2 = (
    "HISTORY_SEARCH=on needs DATABASE_URL: on Railway add a Postgres service and set DATABASE_URL to "
    "its reference variable ${{Postgres.DATABASE_URL}}; or set HISTORY_SEARCH=off"
)
ERR_H3 = (
    "DATABASE_URL must be a postgresql:// or postgres:// URL with a host and a database name (the value is not shown)"
)
ERR_H4 = "ROLE must be app, worker or enqueue (the default is app)"
ERR_H5 = "ROLE={role} runs the history jobs and needs HISTORY_SEARCH=on"
ERR_H6 = "HISTORY_FORGET must be yes, or unset to keep the stored history"
ERR_H7 = (
    "HISTORY_TOKEN_KEY must be 32 random bytes in base64 (44 characters) or in hex (64 characters; the "
    "value is not shown); "
    'make one with: python3 -c "import base64, secrets; '
    'print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"'
)
ERR_H8 = (
    "HISTORY_SEARCH=on with GARMIN_AUTH=full needs HISTORY_TOKEN_KEY, the same value on the app and the "
    "worker: the worker reads the Garmin login from the database with it (see docs/history-worker.md)"
)
ERR_H9 = "WORKER_CONCURRENCY must be a whole number from 1 to 4 (the default is 1)"
ERR_H10 = "HISTORY_FORGET=yes needs DATABASE_URL: there is no database to delete the history from"
ERR_H12 = (
    "HISTORY_TOKEN_KEY is not random (typed text, a repeated pattern or a counting sequence; the value is "
    "not shown): make a new one "
    'with: python3 -c "import base64, secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"'
)
# launch.check_config() adds these when the image lacks a turned-on feature's packages.
ERR_P1 = "PLAN_TOOLS must be off or on (the default is off)"
ERR_P2 = "PLAN_WRITES must be off or on (the default is off)"
ERR_P3 = "PLAN_TOOLS=on needs HISTORY_SEARCH=on: the plans are kept in the history database"
ERR_P4 = "PLAN_TOOLS=on needs GARMIN_AUTH=full: Garmin's Personal API key does not serve the plan's sources"
ERR_P5 = "PLAN_WRITES=on needs PLAN_TOOLS=on"
ERR_P_TRACKING_VALUE = "PLAN_TRACKING must be off or on (the default is off)"
ERR_P_TRACKING_NEEDS = "PLAN_TRACKING=on needs PLAN_TOOLS=on"
ERR_P_ACTIVITY_VALUE = "ACTIVITY_FEEDBACK must be off or on (the default is off)"
ERR_P_ACTIVITY_NEEDS = "ACTIVITY_FEEDBACK=on needs PLAN_TRACKING=on: log_feedback is served only with plan tracking"
ERR_P6 = "PLAN_TOOLS and PLAN_WRITES are read by ROLE=app only: leave them unset on the worker and enqueue services"
ERR_C1 = "CHECKIN must be off or on (the default is off)"
ERR_C2 = "CHECKIN=on needs DATABASE_URL, the URL of the Postgres database that keeps check-ins; or set CHECKIN=off"
ERR_C3 = "CHECKIN is read by ROLE=app only: leave it unset on the worker and enqueue services"
ERR_S1 = "SKILLS must be on or off (the default is on)"
ERR_C5 = "CHECKIN_FORM must be on or off (the default is on)"
ERR_T7 = (
    "TRACING=on needs the OpenTelemetry SDK, which this image does not have: build the image from this "
    "repository's Dockerfile, which always installs config/requirements-telemetry.txt"
)
ERR_H11 = (
    "HISTORY_SEARCH=on (or HISTORY_FORGET=yes) needs the history packages, which this image does not have: "
    "build it with the build argument HISTORY=1 (Railway: add the service variable HISTORY=1 and redeploy)"
)
# The modules ERR_H11 looks for (find_spec, never imported by the check).
HISTORY_PACKAGES = ("psycopg", "langchain_postgres")
ERR_C4 = (
    "CHECKIN=on needs the database driver, which this image does not have: build it with the build argument "
    "HISTORY=1 (Railway: add the service variable HISTORY=1 and redeploy; Docker: the history image)"
)
# The module ERR_C4 looks for.
CHECKIN_PACKAGES = ("psycopg",)
ERR_A1 = "ANALYSIS_STORE must be off or on (the default is off)"
ERR_A2 = (
    "ANALYSIS_STORE=on needs DATABASE_URL, the URL of the Postgres database that keeps the analyses; or set "
    "ANALYSIS_STORE=off"
)
ERR_A3 = (
    "ANALYSIS_STORE=on needs the database driver, which this image does not have: build it with the build argument "
    "HISTORY=1 (Railway: add the service variable HISTORY=1 and redeploy; Docker: the history image)"
)
ERR_L1 = "LOCAL_DB must be off, on, or the absolute path of the database file (the default is off)"
ERR_L2 = (
    "LOCAL_DB is for a local install that Claude starts over stdio: it needs GARMIN_MCP_TRANSPORT=stdio (a hosted "
    "server keeps its data in Postgres, DATABASE_URL)"
)
ERR_L3 = "LOCAL_DB cannot be used with DATABASE_URL or HISTORY_SEARCH=on: use one database, not both"
ERR_L4 = "LOCAL_DB=on needs a home folder (HOME is not set): give the database file's absolute path instead"
ERR_L5 = (
    "PLAN_WRITES=on cannot be used with LOCAL_DB: writing a plan to Garmin needs the sign-in of a hosted server "
    "(the plan:write consent); plan_activate and plan tracking work without it"
)
ERR_L6 = (
    "LOCAL_DB needs Python's sqlite3 module, which this Python does not have: install a Python built with it "
    "(python.org's installers and most system Pythons are)"
)

# Information lines (launch.py logs them at startup; never errors).
NOTE_SDK_DISABLED = "tracing: off, because OTEL_SDK_DISABLED=true"
NOTE_TRACING_OFF_SETTINGS = "tracing: off; OTEL_EXPORTER_OTLP_* settings are set but not used"
NOTE_PLAN_WRITES = (
    "training plans: PLAN_WRITES=on: plan_commit and plan_cancel may write the plan's own workouts "
    "to the Garmin calendar, only for callers whose sign-in carries the plan:write consent"
)
NOTE_HISTORY_OFF_DATABASE = "history search: off; DATABASE_URL is set but only used to forget (HISTORY_FORGET=yes)"
