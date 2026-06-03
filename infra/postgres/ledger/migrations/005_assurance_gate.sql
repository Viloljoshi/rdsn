-- Migration 005: Assurance Gate columns on routing_rules
-- Adds assurance_enabled and assurance_alert_webhook to support the
-- routing assurance gate feature — operators can opt a rule into quality
-- checking and supply a webhook URL to receive alert notifications when
-- assurance checks fail.
--
-- Safe to run on existing databases (PostgreSQL 17):
--   - ADD COLUMN IF NOT EXISTS with NULL/DEFAULT is metadata-only (no table rewrite)
--
-- Usage: psql $DATABASE_URL -f 005_assurance_gate.sql

BEGIN;

ALTER TABLE routing_rules
    ADD COLUMN IF NOT EXISTS assurance_enabled      BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS assurance_alert_webhook TEXT;

COMMIT;
