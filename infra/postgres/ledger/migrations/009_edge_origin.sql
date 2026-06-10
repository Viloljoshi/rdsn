-- 009_edge_origin.sql
-- Flag studies that were anonymised by an edge node and ingested pre-de-identified.
--
-- Edge-origin studies:
--   * are inserted directly at status='anonymised' (no central anonymise step),
--   * have study_instance_uid = the alias UID (central never sees the real UID),
--   * have NO alias_mappings row (central holds no PHI for them),
--   * must therefore NEVER be sent through central re-identification — the result
--     pipeline branches on edge_id to hold de-identified results for edge polling.
--
-- Adding a nullable column is a metadata-only, lock-free change on Postgres.
-- Idempotent; mirror in init/01_schema.sql for fresh installs.

ALTER TABLE studies
    ADD COLUMN IF NOT EXISTS edge_id TEXT;

CREATE INDEX IF NOT EXISTS idx_studies_edge_id
    ON studies (edge_id) WHERE edge_id IS NOT NULL;
