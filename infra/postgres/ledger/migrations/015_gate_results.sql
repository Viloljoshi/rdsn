-- Migration 014: Assurance Gate verdicts.
--
-- The edge's `rshield gate start` is a separate C-STORE SCP that verifies
-- ALREADY-anonymised DICOM (tag-level + burnt-in pixel-level) and posts a
-- PHI-SAFE pass/fail verdict per study (POST /cli/gate/result). This table
-- persists those verdicts so the dashboard can surface a distinct
-- "Assurance Gate" view alongside the normal pipeline studies.
--
-- PHI safety: NO PHI is stored. study_uid_alias is only the trailing slice of
-- the StudyInstanceUID (sent by the edge, never the full UID). indicators are
-- field-name + reason strings produced by the detector with real values already
-- redacted — never raw identifiers and never any pixel content.
--
-- Idempotent (IF NOT EXISTS); safe on existing volumes.

CREATE TABLE IF NOT EXISTS gate_results (
  id                UUID         PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id            TEXT         NOT NULL,
  site              TEXT,
  cli_name          TEXT,                                     -- friendly edge name (cfg.cli_name)
  study_uid_alias   TEXT         NOT NULL,
  status            TEXT         NOT NULL,                    -- pass | fail
  state             TEXT,                                     -- confirmed_clean | suspicious | phi_present
  indicators        JSONB        NOT NULL DEFAULT '[]'::jsonb,
  confidence        REAL,
  instance_count    INTEGER,
  created_at        TIMESTAMPTZ  NOT NULL DEFAULT now(),
  CONSTRAINT gate_results_status_check CHECK (status IN ('pass', 'fail')),
  CONSTRAINT gate_results_state_check CHECK (
    state IS NULL OR state IN ('confirmed_clean', 'suspicious', 'phi_present')
  )
);

-- Dashboard lists newest-first, scoped to the caller's org.
CREATE INDEX IF NOT EXISTS gate_results_org_created_idx ON gate_results (org_id, created_at DESC);
