-- A no-op since 1.2.4, kept so version 4 stays taken in history.schema_migrations.
-- Until 1.2.3 this file turned week-numbered session keys ("w03-long") into date keys. Only pre-release
-- builds of the plan builder wrote those keys: v1.1.0, the first release with plans, shipped this file and
-- already wrote date keys. The old body only updated and deleted rows (no table or column changes), so a
-- database that applied it and a fresh one that runs this file end in the same state.

SELECT 1;
