-- Alias Ledger Database — Phase 1 initialization
-- This script runs once when the db-ledger container is first created.
--
-- Phase 5 (Secure Ledger Service) will add the actual alias mapping tables.
-- Phase 11 (Kubernetes) will evaluate pgaudit configuration.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- Placeholder: Phase 5 will create these tables
-- CREATE TABLE alias_mappings (
--   id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
--   org_id        TEXT NOT NULL,
--   alias_id      UUID NOT NULL,
--   phi_encrypted BYTEA NOT NULL,   -- AES-256-GCM ciphertext
--   iv            BYTEA NOT NULL,   -- GCM initialization vector
--   created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
--   UNIQUE (org_id, alias_id)
-- );
