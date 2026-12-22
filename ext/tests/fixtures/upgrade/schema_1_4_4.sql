-- The Postgres schema as release 1.4.4 leaves it (test_upgrade_1_4_4_pg.py): its migration files and the tables its
-- modules make, copied word for word (comment lines left out). Frozen: never edit it to follow the code.
CREATE SCHEMA IF NOT EXISTS history;
CREATE TABLE IF NOT EXISTS history.schema_migrations (version integer PRIMARY KEY, name text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now());

-- file: 001_history_store.sql
CREATE TABLE IF NOT EXISTS history.meta (
    key        text PRIMARY KEY CHECK (key ~ '^[a-z0-9_.:-]{1,64}$'),
    value      text NOT NULL CHECK (length(value) <= 256),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS history.days (
    account_fp text NOT NULL CHECK (account_fp ~ '^[0-9a-f]{16,64}$'),
    day        date NOT NULL,
    numbers    jsonb NOT NULL CHECK (jsonb_typeof(numbers) = 'object'),
    final      boolean NOT NULL DEFAULT false,
    empty      boolean NOT NULL DEFAULT false,
    rechecked  boolean NOT NULL DEFAULT false,
    fetched_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (account_fp, day)
);
CREATE TABLE IF NOT EXISTS history.weeks (
    account_fp    text NOT NULL CHECK (account_fp ~ '^[0-9a-f]{16,64}$'),
    start_day     date NOT NULL,
    end_day       date NOT NULL,
    numbers       jsonb NOT NULL CHECK (jsonb_typeof(numbers) = 'object'),
    final         boolean NOT NULL DEFAULT false,
    rules_version integer NOT NULL DEFAULT 1,
    updated_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (account_fp, start_day),
    CHECK (end_day = start_day + 6)
);
CREATE INDEX IF NOT EXISTS days_open_idx ON history.days (account_fp, day) WHERE NOT final OR empty;
INSERT INTO history.schema_migrations (version, name) VALUES (1, '001_history_store.sql');

-- file: 002_doc_vectors.sql
CREATE EXTENSION IF NOT EXISTS vector;
CREATE SCHEMA IF NOT EXISTS history;
CREATE TABLE IF NOT EXISTS history.doc_vectors (
        langchain_id UUID PRIMARY KEY,
        content TEXT NOT NULL,
        embedding vector(384) NOT NULL,
        doc_key TEXT NOT NULL,
        kind TEXT NOT NULL,
        start_date TEXT NOT NULL,
        end_date TEXT NOT NULL,
        account_fp TEXT NOT NULL,
        embed_model TEXT NOT NULL,
        langchain_metadata JSON,
        content_tsv tsvector GENERATED ALWAYS AS (to_tsvector('english', content)) STORED
    );
CREATE INDEX IF NOT EXISTS doc_vectors_tsv ON history.doc_vectors USING GIN (content_tsv);
CREATE INDEX IF NOT EXISTS doc_vectors_hnsw ON history.doc_vectors USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS doc_vectors_kind_start ON history.doc_vectors (account_fp, kind, start_date);
INSERT INTO history.schema_migrations (version, name) VALUES (2, '002_doc_vectors.sql');

-- file: 003_training_plans.sql
CREATE TABLE IF NOT EXISTS history.plans (
    plan_id         text PRIMARY KEY,                 -- 32 hex characters (128 random bits)
    account_fp      text NOT NULL,                    -- history_store's account fingerprint
    status          text NOT NULL,                    -- draft, active, cancelled, finished
    current_version integer NOT NULL DEFAULT 1,
    race_date       date NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    activated_at    timestamptz,
    ended_at        timestamptz
);
CREATE UNIQUE INDEX IF NOT EXISTS plans_one_active ON history.plans (account_fp) WHERE status = 'active';
CREATE INDEX IF NOT EXISTS plans_account_updated ON history.plans (account_fp, updated_at);
CREATE TABLE IF NOT EXISTS history.plan_versions (
    plan_id       text NOT NULL REFERENCES history.plans (plan_id) ON DELETE CASCADE,
    version       integer NOT NULL,
    rules_version integer NOT NULL,
    inputs        jsonb NOT NULL,
    body          jsonb NOT NULL,
    content_hash  text NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (plan_id, version)
);
CREATE TABLE IF NOT EXISTS history.plan_workouts (
    plan_id             text NOT NULL REFERENCES history.plans (plan_id) ON DELETE CASCADE,
    workout_key         text NOT NULL,
    version             integer NOT NULL,
    date_local          date NOT NULL,
    role                text NOT NULL,
    dto_hash            text NOT NULL,
    state               text NOT NULL DEFAULT 'pending',
    garmin_workout_id   bigint,
    garmin_schedule_id  bigint,
    state_changed_at    timestamptz NOT NULL DEFAULT now(),
    linked_activity_id  bigint,
    link_status         text,                         -- done, partial (each also _early, _late), replaced, missed
    link_checked_at     timestamptz,
    PRIMARY KEY (plan_id, workout_key)
);
CREATE INDEX IF NOT EXISTS plan_workouts_state ON history.plan_workouts (state);
CREATE TABLE IF NOT EXISTS history.plan_tokens (
    token_hash    text PRIMARY KEY,
    plan_id       text NOT NULL REFERENCES history.plans (plan_id) ON DELETE CASCADE,
    version       integer NOT NULL,
    action        text NOT NULL,                      -- commit, apply, cancel
    ops           jsonb NOT NULL,
    ops_hash      text NOT NULL,
    status        text NOT NULL DEFAULT 'issued',     -- issued, running, partial, done, expired
    result        jsonb,
    created_at    timestamptz NOT NULL DEFAULT now(),
    expires_at    timestamptz NOT NULL,
    first_used_at timestamptz,
    done_at       timestamptz
);
CREATE INDEX IF NOT EXISTS plan_tokens_expires ON history.plan_tokens (expires_at);
CREATE TABLE IF NOT EXISTS history.plan_feedback (
    plan_id       text NOT NULL REFERENCES history.plans (plan_id) ON DELETE CASCADE,
    workout_key   text NOT NULL,
    rpe           smallint,
    pain          smallint,
    pain_location text,
    sharp         boolean NOT NULL DEFAULT false,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (plan_id, workout_key)
);
CREATE TABLE IF NOT EXISTS history.plan_changes (
    change_id   text PRIMARY KEY,
    plan_id     text NOT NULL REFERENCES history.plans (plan_id) ON DELETE CASCADE,
    week_start  date NOT NULL,
    kind        text NOT NULL,
    from_value  jsonb,
    to_value    jsonb,
    reason      text NOT NULL,
    evidence    jsonb,
    status      text NOT NULL DEFAULT 'proposed',
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);
INSERT INTO history.schema_migrations (version, name) VALUES (3, '003_training_plans.sql');

-- file: 004_date_session_keys.sql
SELECT 1;
INSERT INTO history.schema_migrations (version, name) VALUES (4, '004_date_session_keys.sql');

-- file: 005_day_feedback.sql
CREATE TABLE IF NOT EXISTS history.day_feedback (
    account_fp    text NOT NULL,                      -- history_store's account fingerprint
    day           date NOT NULL,                      -- the session's local date (REPORT_TZ)
    rpe           smallint,
    pain          smallint,
    pain_location text,
    sharp         boolean NOT NULL DEFAULT false,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (account_fp, day)
);
INSERT INTO history.schema_migrations (version, name) VALUES (5, '005_day_feedback.sql');

-- file: 006_checkins.sql
CREATE SCHEMA IF NOT EXISTS history;
CREATE TABLE IF NOT EXISTS history.meta (
    key        text PRIMARY KEY CHECK (key ~ '^[a-z0-9_.:-]{1,64}$'),
    value      text NOT NULL CHECK (length(value) <= 256),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS history.checkins (
    account_fp    text NOT NULL,                      -- history_store's account fingerprint
    day           date NOT NULL,                      -- the local date (REPORT_TZ)
    feel          smallint,                           -- 1-5, 5 best
    legs          text,                               -- fresh | normal | heavy | sore
    symptoms      text,                               -- none | nose_throat | chest_fever_aches
    pain          smallint,                           -- 0-10
    pain_location text,                               -- plan_store.PAIN_LOCATIONS
    sharp         boolean,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (account_fp, day)
);
INSERT INTO history.schema_migrations (version, name) VALUES (6, '006_checkins.sql');

-- file: 007_activity_feedback.sql
CREATE TABLE IF NOT EXISTS history.activity_feedback (
    account_fp       text NOT NULL,                     -- history_store's account fingerprint
    activity_id      bigint NOT NULL,                   -- Garmin's activity id
    day              date,                              -- the activity's local date (Garmin's startTimeLocal)
    sport            text NOT NULL,                     -- run | bike | swim | other
    band             text,                              -- easy | moderate | hard; null: Garmin gave no label
    moving_s         integer,                           -- Garmin's moving time; null: Garmin gave none
    rpe              smallint NOT NULL,                 -- 1-10
    equipment        text[],                            -- activity_feedback.EQUIPMENT; null: never given; '{}': none
    lengths_override jsonb NOT NULL DEFAULT '[]',       -- [{"length": n, "class": c}], activity_feedback.LENGTH_CLASSES
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (account_fp, activity_id)
);
CREATE INDEX IF NOT EXISTS activity_feedback_history
    ON history.activity_feedback (account_fp, sport, band, day);
INSERT INTO history.schema_migrations (version, name) VALUES (7, '007_activity_feedback.sql');

-- file: 008_activity_analysis.sql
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
INSERT INTO history.schema_migrations (version, name) VALUES (8, '008_activity_analysis.sql');

-- from: jobqueue.QUEUE_DDL
CREATE SCHEMA IF NOT EXISTS history;
CREATE TABLE IF NOT EXISTS history.jobs (
    id               bigserial PRIMARY KEY,
    kind             text NOT NULL CHECK (kind ~ '^[a-z_]{1,32}$'),
    key              text NOT NULL CHECK (key ~ '^[A-Za-z0-9_:.-]{1,128}$'),
    payload          jsonb NOT NULL DEFAULT '{}'::jsonb,
    status           text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'done', 'failed')),
    priority         integer NOT NULL DEFAULT 0,
    attempts         integer NOT NULL DEFAULT 0,
    max_attempts     integer NOT NULL DEFAULT 6,
    next_run_at      timestamptz NOT NULL DEFAULT now(),
    lease_until      timestamptz,
    worker_id        text,
    claim_token      text,
    last_error_group text CHECK (last_error_group IS NULL OR last_error_group ~ '^[a-z_]{1,32}$'),
    traceparent      text,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    finished_at      timestamptz,
    rerun            boolean NOT NULL DEFAULT false,
    reruns           integer NOT NULL DEFAULT 0
);
ALTER TABLE history.jobs ADD COLUMN IF NOT EXISTS rerun boolean NOT NULL DEFAULT false;
ALTER TABLE history.jobs ADD COLUMN IF NOT EXISTS reruns integer NOT NULL DEFAULT 0;
CREATE UNIQUE INDEX IF NOT EXISTS jobs_key_unfinished ON history.jobs (key) WHERE status IN ('queued', 'running');
CREATE INDEX IF NOT EXISTS jobs_ready ON history.jobs (priority DESC, next_run_at, id) WHERE status = 'queued';
CREATE INDEX IF NOT EXISTS jobs_running_lease ON history.jobs (lease_until) WHERE status = 'running';
CREATE INDEX IF NOT EXISTS jobs_finished ON history.jobs (finished_at) WHERE status IN ('done', 'failed');

-- from: garmin_guard_pg.GUARD_DDL
CREATE SCHEMA IF NOT EXISTS history;
CREATE TABLE IF NOT EXISTS history.guard_state (
    id              smallint PRIMARY KEY CHECK (id = 1),
    cooldown_until  double precision,
    cooldown_group  text CHECK (cooldown_group IS NULL OR cooldown_group ~ '^[a-z_]{1,32}$'),
    last_live_at    double precision,
    last_token_at   double precision,
    day_key         date,
    day_count       integer NOT NULL DEFAULT 0
);
ALTER TABLE history.guard_state ADD COLUMN IF NOT EXISTS rate_limited_until double precision;
ALTER TABLE history.guard_state ADD COLUMN IF NOT EXISTS login_until double precision;
ALTER TABLE history.guard_state ADD COLUMN IF NOT EXISTS last_ok_at double precision;
ALTER TABLE history.guard_state ADD COLUMN IF NOT EXISTS last_fail_at double precision;
ALTER TABLE history.guard_state ADD COLUMN IF NOT EXISTS last_fail_group text
    CHECK (last_fail_group IS NULL OR last_fail_group ~ '^[a-z_]{1,32}$');
INSERT INTO history.guard_state (id) VALUES (1) ON CONFLICT (id) DO NOTHING;

-- from: worker_garmin.TOKEN_DDL
CREATE SCHEMA IF NOT EXISTS history;
CREATE TABLE IF NOT EXISTS history.garmin_token (
    id          smallint PRIMARY KEY CHECK (id = 1),
    nonce       bytea NOT NULL,
    sealed      bytea NOT NULL,
    digest      text,
    updated_at  timestamptz NOT NULL DEFAULT now()
);
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_schema = 'history' AND table_name = 'garmin_token'
                 AND column_name = 'digest' AND is_nullable = 'NO') THEN
        ALTER TABLE history.garmin_token ALTER COLUMN digest DROP NOT NULL;
    END IF;
END
$$;
