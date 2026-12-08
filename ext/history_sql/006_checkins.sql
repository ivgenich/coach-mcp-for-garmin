-- The morning check-in (1.3.0, CHECKIN=on; checkin_store.py, checkin_tools.py): how the athlete feels, their
-- legs, their symptom group and pain, one record per account and local date. Numbers and fixed words only:
-- never names, notes, symptom words or free text. Every field may be null: null means "not asked or not
-- answered", never "none". Values are checked in Python (checkin.py), not by CHECK constraints, as in 003 and 005.
-- Applied two ways, so CHECKIN=on works without HISTORY_SEARCH: as version 6 by history_store.migrate(), and on
-- its own by checkin_store.PgCheckinStore.migrate() (this same file, under the same advisory lock, not recorded
-- in schema_migrations). Every statement is idempotent. history.meta is 001's table word for word, for a
-- database where 001 never ran: the account fingerprint's salt lives there.
-- Retention: 90 days after the day, enforced on every write and every read, at each app start with DATABASE_URL,
-- and by history_jobs.sweep when the history worker runs; log_checkin's clear and clear_all delete;
-- HISTORY_FORGET drops the schema with it.
-- A build before 1.3.0 never reads this table and skips this version (it runs only its own files).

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
