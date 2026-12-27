-- The server's copies of planned workouts (1.4.8, ANALYSIS_STORE=on; workout_copies.py, workout_copy_tools.py).
-- Garmin drops a synced workout from the calendar once it is done, and with it the targets analyze_activity compares
-- the laps with: the copy keeps them. Numbers and fixed code words only (workout_copies.check_steps): the workout's
-- name is kept as a keyed hash, to be compared with an activity's name, never as text.
-- Applied two ways, like 008: as version 9 by history_store.migrate(), and on its own by
-- workout_copies.PgWorkoutCopies.migrate() (this same file, under the same advisory lock, not recorded in
-- schema_migrations). Every statement is idempotent. Retention: the analyses' (history_extract.RETENTION_DAYS after
-- the planned day), on every write, at each app start and by history_jobs.sweep; HISTORY_FORGET drops the schema
-- with it. A build before 1.4.8 never reads this table and skips this version.

CREATE SCHEMA IF NOT EXISTS history;

CREATE TABLE IF NOT EXISTS history.workout_copies (
    account_fp text NOT NULL,                    -- history_store's account fingerprint
    day        date NOT NULL,                    -- the day the workout was planned for
    workout_id bigint NOT NULL,                  -- Garmin's workout id
    sport      text NOT NULL,                    -- run | bike | swim | other
    name_hash  text,                             -- HMAC-SHA256 of the name under the fingerprint; null: no name
    steps      jsonb NOT NULL,                   -- the workout's steps: numbers and code words only
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (account_fp, day, workout_id)
);

CREATE INDEX IF NOT EXISTS workout_copies_day ON history.workout_copies (day);
