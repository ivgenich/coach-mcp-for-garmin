-- Effort and pain logged by date (1.2.5, plan_store.save_day_feedback): log_feedback's date form, for a
-- session that is not one of the server plan's own (a coach's workout synced to the Garmin calendar, another
-- calendar workout, an unplanned session). One record per account and local date, the same numbers and fixed
-- location list as plan_feedback; never names, notes, symptoms or free text. Values are checked in plan_store
-- (Python), not by CHECK constraints, as in 003.
-- Retention: history_jobs.sweep (plan_store.retention: 392 days after the day); log_feedback's clear removes
-- one day; HISTORY_FORGET removes the schema with everything. A build before 1.2.5 never reads this table
-- and skips this version (it runs only its own files), so a rollback keeps working with the table present.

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
