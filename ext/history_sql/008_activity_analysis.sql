-- Stored activity analyses (1.4.0, ANALYSIS_STORE=on; analysis_store.py, analysis_jobs.py, analysis_tools.py):
-- analyze_activity's result for one activity under one rules version, and the compact numeric extract it was
-- derived from (per lap and per pool length), so a rules-version change re-derives every result without calling
-- Garmin. Numbers and fixed code words only (analysis_store.clean_result and check_extract): never a name, note,
-- description or other Garmin text. get_metric_trend reads `metrics` (analysis_trend.session_metrics).
-- Applied two ways, so ANALYSIS_STORE=on works without HISTORY_SEARCH (no backfill then): as version 8 by
-- history_store.migrate(), and on its own by analysis_store.PgAnalysisStore.migrate() (this same file, under the
-- same advisory lock, not recorded in schema_migrations). Every statement is idempotent. history.meta is 001's
-- table word for word, for a database where 001 never ran: the account fingerprint's salt lives there.
-- Retention: the history's (history_extract.RETENTION_DAYS after the activity's day), on every write and read,
-- at each app start with DATABASE_URL, and by history_jobs.sweep when the worker runs; HISTORY_FORGET drops the
-- schema with it. A build before 1.4.0 never reads this table and skips this version.

CREATE SCHEMA IF NOT EXISTS history;

CREATE TABLE IF NOT EXISTS history.meta (
    key        text PRIMARY KEY CHECK (key ~ '^[a-z0-9_.:-]{1,64}$'),
    value      text NOT NULL CHECK (length(value) <= 256),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS history.activity_analysis (
    account_fp      text NOT NULL,                    -- history_store's account fingerprint
    activity_id     bigint NOT NULL,                  -- Garmin's activity id
    rules_version   text NOT NULL,                    -- analyze_activity's ANALYSIS_RULES_VERSION
    day             date NOT NULL,                    -- the activity's local start date (REPORT_TZ)
    sport           text NOT NULL,                    -- run | bike | swim | other
    metrics_version integer NOT NULL,                 -- analysis_trend.METRICS_VERSION
    result          jsonb NOT NULL,                   -- the cleaned result: numbers and code words only
    metrics         jsonb NOT NULL,                   -- the trend numbers and the reasons for the missing ones
    extract         jsonb NOT NULL,                   -- the compact numeric extract (re-derivation input)
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (account_fp, activity_id, rules_version)
);

CREATE INDEX IF NOT EXISTS activity_analysis_trend
    ON history.activity_analysis (account_fp, sport, day);
CREATE INDEX IF NOT EXISTS activity_analysis_day ON history.activity_analysis (day);
