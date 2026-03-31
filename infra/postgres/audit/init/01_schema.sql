-- Audit Log Database — Phase 1 initialization
-- This script runs once when the db-audit container is first created.
--
-- Phase 8 (Audit Log Service) will add the append-only audit record tables
-- with hash-chain tamper evidence (HIPAA audit control requirement).
-- Phase 11 (Kubernetes) will evaluate pgaudit configuration.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- Placeholder: Phase 8 will create these tables
-- CREATE TABLE audit_records (
--   id            BIGSERIAL PRIMARY KEY,
--   event_type    TEXT NOT NULL,
--   org_id        TEXT NOT NULL,
--   study_id      TEXT,
--   alias_id      UUID,
--   actor         TEXT NOT NULL,
--   ts            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
--   outcome       TEXT NOT NULL,          -- 'success' | 'failure'
--   sha256        TEXT NOT NULL,          -- SHA-256 of this record's content
--   prev_sha256   TEXT                    -- SHA-256 of the previous record (chain integrity)
-- );
-- Hash chaining makes log tampering detectable — required for HIPAA audit controls.
