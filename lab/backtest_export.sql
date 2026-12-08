-- The export lab/backtest.py reads (docs/backtest.md): one JSON line per table, numbers and fixed words only.
-- Read-only: four SELECTs, no write. Run it with psql against the server's own database and keep the file
-- outside the repository:
--   psql "$DATABASE_URL" -At -f lab/backtest_export.sql > ~/backtest/history.jsonl
-- A table that does not exist (the check-in never turned on, no plan tools) prints an error on stderr and
-- psql goes on with the next line; the backtest then says the table was not in the export.

SELECT json_build_object('format', 'coach-backtest-export', 'table', 'days', 'rows', COALESCE(
    (SELECT json_agg(json_build_object('account_fp', account_fp, 'day', day, 'empty', empty, 'numbers', numbers)
                     ORDER BY account_fp, day)
       FROM history.days), '[]'::json));

SELECT json_build_object('format', 'coach-backtest-export', 'table', 'checkins', 'rows', COALESCE(
    (SELECT json_agg(json_build_object('account_fp', account_fp, 'day', day, 'feel', feel, 'legs', legs,
                                       'symptoms', symptoms, 'pain', pain, 'sharp', sharp)
                     ORDER BY account_fp, day)
       FROM history.checkins), '[]'::json));

SELECT json_build_object('format', 'coach-backtest-export', 'table', 'day_feedback', 'rows', COALESCE(
    (SELECT json_agg(json_build_object('account_fp', account_fp, 'day', day, 'pain', pain, 'sharp', sharp)
                     ORDER BY account_fp, day)
       FROM history.day_feedback), '[]'::json));

SELECT json_build_object('format', 'coach-backtest-export', 'table', 'plan_feedback', 'rows', COALESCE(
    (SELECT json_agg(json_build_object('account_fp', p.account_fp, 'day', w.date_local, 'pain', f.pain,
                                       'sharp', f.sharp)
                     ORDER BY p.account_fp, w.date_local)
       FROM history.plan_feedback f
       JOIN history.plan_workouts w USING (plan_id, workout_key)
       JOIN history.plans p USING (plan_id)), '[]'::json));
