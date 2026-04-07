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
-- Run this statement separately after the transaction above has committed.
CREATE INDEX CONCURRENTLY IF NOT EXISTS studies_alias_study_uid_idx
  ON studies (alias_study_uid)
  WHERE alias_study_uid IS NOT NULL;
