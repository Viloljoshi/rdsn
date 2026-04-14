-- Migration 006: AI result delivery infrastructure
-- Adds index on studies.study_instance_uid for fast result lookup,
-- two result-return columns on routing_rules, and extends the status
-- CHECK constraint to cover the four new AI result delivery states.
-- Safe to run on existing volumes; all statements are idempotent.

-- Fast lookup of studies by study_instance_uid (used by result ingest worker)
CREATE INDEX IF NOT EXISTS idx_studies_study_instance_uid
  ON studies (study_instance_uid);

-- Result-return configuration columns on routing_rules
ALTER TABLE routing_rules
  ADD COLUMN IF NOT EXISTS result_return_enabled BOOLEAN NOT NULL DEFAULT TRUE,
  ADD COLUMN IF NOT EXISTS result_return_ae_override JSONB;

-- Extend status CHECK constraint to include AI result delivery states
-- DROP/ADD CONSTRAINT acquires a brief ACCESS EXCLUSIVE lock — acceptable for demo scope.
ALTER TABLE studies DROP CONSTRAINT IF EXISTS studies_status_check;
ALTER TABLE studies ADD CONSTRAINT studies_status_check CHECK (
  status IN (
    -- Existing linear pipeline
    'receiving',
    'received',
    'anonymising',
    'anonymised',
    'delivered',
    'restoring',
    'restored',
    -- AI routing branch states (R22a)
    'pending_review',
    'blocked',
    'forwarding',
    'forwarded',
    'results_received',
    'reidentifying',
    'ai_completed',
    'forwarding_failed',
    -- AI result delivery branch
    'ai_result_received',
    'ai_result_available',
    'ai_result_delivered',
    'ai_result_failed'
  )
);
