-- Migration 002: Platform Settings
-- Adds a key-value configuration table for runtime-configurable platform settings.
-- The gateway seeds and reads this table to support dynamic configuration
-- (e.g. the PACS Simulator webhook URL) without requiring service restarts.
--
-- Usage: psql $DATABASE_URL -f 002_platform_settings.sql

BEGIN;

CREATE TABLE IF NOT EXISTS platform_settings (
  key        TEXT        PRIMARY KEY,
  value      TEXT        NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Auto-update updated_at on every row change.
CREATE OR REPLACE FUNCTION set_platform_settings_updated_at()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
  NEW.updated_at = now();
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS platform_settings_updated_at ON platform_settings;
CREATE TRIGGER platform_settings_updated_at
  BEFORE UPDATE ON platform_settings
  FOR EACH ROW EXECUTE FUNCTION set_platform_settings_updated_at();

COMMIT;
