-- 008_edge_revocation.sql
-- Edge enrollment support: a revocation list keyed on edge_id.
--
-- An enrolled edge node authenticates with a long-lived edge JWT (aud="edge",
-- signed with a SEPARATE key from the user/admin jwt_secret). To cut off a
-- decommissioned or compromised edge without rotating the global signing key,
-- require_edge checks this table on every edge request.
--
-- Idempotent (safe to re-apply); mirror in init/01_schema.sql for fresh installs.

CREATE TABLE IF NOT EXISTS edge_revocations (
    edge_id    TEXT        PRIMARY KEY,
    org_id     TEXT        NOT NULL,
    reason     TEXT,
    revoked_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
