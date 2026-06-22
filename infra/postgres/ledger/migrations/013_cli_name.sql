-- Migration 013: bring study provenance columns current on existing volumes.
--
-- New in this migration: cli_name — the edge package builder lets an admin name
-- the CLI; that name is reported with every study status event so the dashboard
-- can show which edge a study came from.
--
-- Also backfills anon_profile and compliance_codes: these columns were added to
-- init/01_schema.sql but never had a migration, so volumes created before they
-- existed are missing them — which makes GET /studies/{id} fail with
-- UndefinedColumnError ("Unable to Load Study"). IF NOT EXISTS makes this safe
-- on both fresh and partially-migrated databases.

ALTER TABLE studies ADD COLUMN IF NOT EXISTS cli_name TEXT;
ALTER TABLE studies ADD COLUMN IF NOT EXISTS anon_profile TEXT;
ALTER TABLE studies ADD COLUMN IF NOT EXISTS compliance_codes TEXT[];
