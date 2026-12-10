-- How one Garmin activity felt (1.4.0, ACTIVITY_FEEDBACK=on; activity_feedback.py, plan_store's
-- save_activity_feedback): log_feedback's activity form. One record per account and Garmin activity, so a brick or
-- two swims on one day each get their own. rpe on log_feedback's 1-10 scale; for a swim the equipment from a fixed
-- list and lengths of another kind (length number and a fixed class). Beside them what Garmin's activity summary
-- said when it was logged: the activity's local date, its sport group, an intensity band from Garmin's
-- training-effect label and the moving time (sRPE = rpe x moving minutes is computed on read, never stored or
-- estimated). Numbers and fixed words only: never names, notes, pain, symptoms or free text. Values are checked in
-- Python (activity_feedback.py), not by CHECK constraints, as in 003, 005 and 006.
-- Retention: history_jobs.sweep (plan_store.retention: 392 days after the activity's day, as feedback by date and
-- the history index); log_feedback's clear removes one activity; HISTORY_FORGET removes the schema with
-- everything. A build before 1.4.0 never reads this table and skips this version (it runs only its own files).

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
