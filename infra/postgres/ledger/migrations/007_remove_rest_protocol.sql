-- Migration 007: Remove 'rest' from ai_destinations.protocol allowed values
-- Migrates any existing 'rest' destinations to 'dicomweb' (identical field set),
-- then tightens the CHECK constraint to only allow 'dicomweb' and 'cstore'.
-- Safe to run on existing volumes; idempotent UPDATE runs before constraint change.

-- Step 1: Migrate existing 'rest' rows to 'dicomweb'
UPDATE ai_destinations
  SET protocol = 'dicomweb'
WHERE protocol = 'rest';

-- Step 2: Replace the protocol CHECK constraint
-- The inline CHECK created in init/01_schema.sql gets the auto-name
-- ai_destinations_protocol_check by PostgreSQL convention.
ALTER TABLE ai_destinations DROP CONSTRAINT IF EXISTS ai_destinations_protocol_check;
ALTER TABLE ai_destinations ADD CONSTRAINT ai_destinations_protocol_check
  CHECK (protocol IN ('dicomweb', 'cstore'));
