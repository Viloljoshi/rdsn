-- Migration 001: Study-Level Processing
-- Adds columns and constraint updates required for the study-level pipeline refactor.
-- Safe to run against a live database (PostgreSQL 17):
--   - ADD COLUMN with a constant default is metadata-only (no table rewrite).
--   - DROP/ADD CONSTRAINT acquires a brief ACCESS EXCLUSIVE lock — acceptable for demo scope.
--   - CREATE INDEX CONCURRENTLY is in its own transaction (cannot run inside a BEGIN block).
--
-- Usage: psql $DATABASE_URL -f 001_study_level_processing.sql

BEGIN;

-- Add new columns (idempotent with IF NOT EXISTS)
ALTER TABLE studies
  ADD COLUMN IF NOT EXISTS alias_study_uid       TEXT,
  ADD COLUMN IF NOT EXISTS files_received        INTEGER NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS last_file_received_at TIMESTAMPTZ;

-- Update status CHECK constraint to include the new 'receiving' state
ALTER TABLE studies DROP CONSTRAINT IF EXISTS studies_status_check;
ALTER TABLE studies ADD CONSTRAINT studies_status_check CHECK (
  status IN (
    'receiving',
    'received',
    'anonymising',
    'anonymised',
    'delivered',
    'restoring',
    'restored'
  )
);

COMMIT;

-- CREATE INDEX CONCURRENTLY cannot run inside a transaction block.
-- Run these statements separately after the transaction above has committed.
-- They are idempotent (IF NOT EXISTS) and safe to re-run on databases that
-- already have these indexes from 01_schema.sql.

-- Required by the timer loop (idle receiving-study scan) and list endpoint.
CREATE INDEX CONCURRENTLY IF NOT EXISTS studies_org_status_idx
  ON studies (org_id, status);

-- Required by every alias_id lookup (deliver, restore, download).
CREATE INDEX CONCURRENTLY IF NOT EXISTS studies_alias_id_idx
  ON studies (alias_id)
  WHERE alias_id IS NOT NULL;

-- Required by anonymisation engine lookups by StudyInstanceUID.
CREATE INDEX CONCURRENTLY IF NOT EXISTS studies_alias_study_uid_idx
  ON studies (alias_study_uid)
  WHERE alias_study_uid IS NOT NULL;
