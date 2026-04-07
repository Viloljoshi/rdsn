-- Audit Log Database — Phase 2 (demo scope)
-- Runs once on first container start via docker-entrypoint-initdb.d.
-- Destroy volume to re-run: make destroy FORCE=1 && make up
--
-- Note: Hash chaining (tamper evidence) is deferred to production scope.
-- This demo implementation is append-only but not tamper-evident.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- -------------------------------------------------------------------------
-- audit_events
--   Append-only audit trail. No DELETE or UPDATE is permitted by the
--   Audit Log service — enforced at the application layer.
--   study_instance_uid is stored here for internal cross-referencing but
--   is NEVER returned in any client-facing API response (see gateway proxy).
-- -------------------------------------------------------------------------
CREATE TABLE audit_events (
  id                 BIGSERIAL   PRIMARY KEY,
  event_type         TEXT        NOT NULL,
  org_id             TEXT        NOT NULL,
  study_instance_uid TEXT,
  alias_id           UUID,
  actor              TEXT,
  outcome            TEXT        NOT NULL,
  metadata           JSONB,
  created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Optimised for dashboard audit viewer: latest events per org first.
CREATE INDEX audit_events_org_time_idx ON audit_events (org_id, created_at DESC);
-- Allow fast lookup by alias_id (study detail audit trail).
CREATE INDEX audit_events_alias_id_idx ON audit_events (alias_id) WHERE alias_id IS NOT NULL;
