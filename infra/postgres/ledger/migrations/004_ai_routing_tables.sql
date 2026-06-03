-- Migration 004: Enterprise AI Routing Tables
-- Creates anon_profiles, ai_destinations, routing_rules tables and seeds 3
-- built-in preset anonymization profiles. Extends the studies table with
-- routing metadata columns. Updates the status CHECK constraint to include
-- the 8 new AI routing pipeline states (R22a).
--
-- Safe to run on existing databases (PostgreSQL 17):
--   - ADD COLUMN with NULL/DEFAULT is metadata-only (no table rewrite)
--   - DROP/ADD CONSTRAINT acquires a brief ACCESS EXCLUSIVE lock
--   - CREATE TABLE IF NOT EXISTS is idempotent
--   - INSERT ... WHERE NOT EXISTS is idempotent
--
-- Usage: psql $DATABASE_URL -f 004_ai_routing_tables.sql

BEGIN;

-- -------------------------------------------------------------------------
-- anon_profiles — configurable anonymization profiles (PS3.15, R7-R10)
--   org_id IS NULL → built-in preset (is_preset=TRUE), read-only for admins.
--   org_id IS NOT NULL → org-scoped clone, admin can edit/delete.
--   tag_actions JSONB: keys are 8-char hex tag addresses (GGGGEEEE, lowercase),
--   values are "remove" | "keep" | "replace" | "offset".
--   The anonymization engine defaults to "remove" for unlisted tags.
--   base_profile drives private-tag handling: 'research' retains safe private
--   tags (skips ds.remove_private_tags()); others always strip them.
-- -------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS anon_profiles (
  id           SERIAL       PRIMARY KEY,
  org_id       TEXT,
  name         TEXT         NOT NULL,
  description  TEXT,
  base_profile TEXT         CHECK (base_profile IN ('strict', 'ai_friendly', 'research')),
  tag_actions  JSONB        NOT NULL DEFAULT '{}',
  is_preset    BOOLEAN      NOT NULL DEFAULT FALSE,
  created_at   TIMESTAMPTZ  NOT NULL DEFAULT now(),
  updated_at   TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE OR REPLACE FUNCTION set_anon_profiles_updated_at()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
  NEW.updated_at = now();
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS anon_profiles_updated_at ON anon_profiles;
CREATE TRIGGER anon_profiles_updated_at
  BEFORE UPDATE ON anon_profiles
  FOR EACH ROW EXECUTE FUNCTION set_anon_profiles_updated_at();

-- -------------------------------------------------------------------------
-- ai_destinations — AI vendor endpoint configurations (R15-R16)
--   Credentials stored AES-256-GCM encrypted (encrypted_credentials +
--   credentials_nonce). Webhook HMAC secret stored separately.
--   tls_required enforced at creation time: HTTP-only URLs are rejected
--   in application code before the row is written.
-- -------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ai_destinations (
  id                        SERIAL       PRIMARY KEY,
  org_id                    TEXT         NOT NULL,
  name                      TEXT         NOT NULL,
  protocol                  TEXT         NOT NULL
                              CHECK (protocol IN ('dicomweb', 'rest', 'cstore')),
  endpoint_url              TEXT,
  ae_title                  TEXT,
  host                      TEXT,
  port                      INTEGER,
  encrypted_credentials     BYTEA,
  credentials_nonce         BYTEA,
  retry_max                 INTEGER      NOT NULL DEFAULT 3,
  retry_backoff_seconds     INTEGER      NOT NULL DEFAULT 30,
  result_timeout_hours      INTEGER      NOT NULL DEFAULT 24,
  return_method             TEXT
                              CHECK (return_method IN ('webhook', 'dicom_cstore', 'poll', 'none')),
  expected_result_format    TEXT         NOT NULL DEFAULT 'auto',
  webhook_secret_encrypted  BYTEA,
  webhook_secret_nonce      BYTEA,
  tls_required              BOOLEAN      NOT NULL DEFAULT TRUE,
  enabled                   BOOLEAN      NOT NULL DEFAULT TRUE,
  created_at                TIMESTAMPTZ  NOT NULL DEFAULT now(),
  updated_at                TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE OR REPLACE FUNCTION set_ai_destinations_updated_at()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
  NEW.updated_at = now();
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS ai_destinations_updated_at ON ai_destinations;
CREATE TRIGGER ai_destinations_updated_at
  BEFORE UPDATE ON ai_destinations
  FOR EACH ROW EXECUTE FUNCTION set_ai_destinations_updated_at();

-- -------------------------------------------------------------------------
-- routing_rules — declarative tag-based routing to AI destinations (R1-R6)
--   conditions JSONB: array of {"tag": "<dicom_keyword>", "value": "<str>"}
--   objects evaluated with implicit AND logic.
--   UNIQUE (org_id, priority) enforces single-winner ordering.
-- -------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS routing_rules (
  id             SERIAL      PRIMARY KEY,
  org_id         TEXT        NOT NULL,
  name           TEXT        NOT NULL,
  priority       INTEGER     NOT NULL,
  destination_id INTEGER     REFERENCES ai_destinations(id) ON DELETE SET NULL,
  profile_id     INTEGER     REFERENCES anon_profiles(id)   ON DELETE SET NULL,
  conditions     JSONB       NOT NULL DEFAULT '[]',
  enabled        BOOLEAN     NOT NULL DEFAULT TRUE,
  created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (org_id, priority)
);

CREATE OR REPLACE FUNCTION set_routing_rules_updated_at()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
  NEW.updated_at = now();
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS routing_rules_updated_at ON routing_rules;
CREATE TRIGGER routing_rules_updated_at
  BEFORE UPDATE ON routing_rules
  FOR EACH ROW EXECUTE FUNCTION set_routing_rules_updated_at();

-- -------------------------------------------------------------------------
-- Extend studies with routing metadata (R3, R22a)
--   Extracted during C-STORE ingestion for routing rule evaluation.
--   matched_rule_id / matched_destination_id set by anon engine on match.
-- -------------------------------------------------------------------------
ALTER TABLE studies
  ADD COLUMN IF NOT EXISTS modality               TEXT,
  ADD COLUMN IF NOT EXISTS body_part_examined     TEXT,
  ADD COLUMN IF NOT EXISTS study_description      TEXT,
  ADD COLUMN IF NOT EXISTS referring_physician    TEXT,
  ADD COLUMN IF NOT EXISTS institution_name       TEXT,
  ADD COLUMN IF NOT EXISTS matched_rule_id        INTEGER
    REFERENCES routing_rules(id)   ON DELETE SET NULL,
  ADD COLUMN IF NOT EXISTS matched_destination_id INTEGER
    REFERENCES ai_destinations(id) ON DELETE SET NULL;

-- -------------------------------------------------------------------------
-- Extend status CHECK constraint to include AI routing pipeline states (R22a)
-- -------------------------------------------------------------------------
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
    'forwarding_failed'
  )
);

-- -------------------------------------------------------------------------
-- Seed built-in preset anonymization profiles (R10)
--
-- tag_actions keys: 8-char lowercase hex "ggggeeee" (group+element).
-- The anonymization engine defaults to "remove" for unlisted tags.
--
-- DICOM PS3.15 code applicability per profile:
--   Strict      → 113100 (Basic Confidentiality Profile)
--   AI-Friendly → 113100 + 113106 (Retain Longitudinal Temporal Information)
--                        + 113108 (Retain Patient Characteristics)
--   Research    → 113100 + 113106 + 113108 + 113111 (Retain Safe Private)
--
-- INSERT ... WHERE NOT EXISTS makes this idempotent.
-- -------------------------------------------------------------------------

-- Strict: removes all PHI tags and private tags (base HIPAA Safe Harbor).
INSERT INTO anon_profiles (org_id, name, description, base_profile, tag_actions, is_preset)
SELECT NULL,
       'Strict',
       'Basic Confidentiality Profile — removes all PHI and private tags (DICOM 113100)',
       'strict',
       '{
  "00080020": "remove",
  "00080021": "remove",
  "00080022": "remove",
  "00080023": "remove",
  "00080025": "remove",
  "00080030": "remove",
  "00080031": "remove",
  "00080032": "remove",
  "00080033": "remove",
  "00080035": "remove",
  "00080050": "remove",
  "00080080": "remove",
  "00080081": "remove",
  "00080082": "remove",
  "00080090": "remove",
  "00080092": "remove",
  "00080094": "remove",
  "00081010": "remove",
  "00081030": "remove",
  "0008103e": "remove",
  "00081040": "remove",
  "00081048": "remove",
  "00081050": "remove",
  "00081060": "remove",
  "00081070": "remove",
  "00081080": "remove",
  "00082111": "remove",
  "00100010": "remove",
  "00100020": "remove",
  "00100021": "remove",
  "00100030": "remove",
  "00100040": "remove",
  "00101000": "remove",
  "00101001": "remove",
  "00101010": "remove",
  "00101020": "remove",
  "00101030": "remove",
  "00101040": "remove",
  "00101090": "remove",
  "00102000": "remove",
  "00102110": "remove",
  "00102150": "remove",
  "00102152": "remove",
  "00102154": "remove",
  "00102160": "remove",
  "001021c0": "remove",
  "001021d0": "remove",
  "00102297": "remove",
  "00102299": "remove",
  "00104000": "remove",
  "00180010": "remove",
  "00181000": "remove",
  "00181030": "remove",
  "00200010": "remove",
  "00400006": "remove",
  "00401102": "remove",
  "00401104": "remove"
}'::jsonb,
       TRUE
WHERE NOT EXISTS (
  SELECT 1 FROM anon_profiles WHERE name = 'Strict' AND is_preset = TRUE
);

-- AI-Friendly: retains patient characteristics + date offsets for AI model accuracy.
INSERT INTO anon_profiles (org_id, name, description, base_profile, tag_actions, is_preset)
SELECT NULL,
       'AI-Friendly',
       'Retains age/sex/size/weight and date offsets for AI model accuracy (DICOM 113100+113106+113108)',
       'ai_friendly',
       '{
  "00080020": "offset",
  "00080021": "offset",
  "00080022": "offset",
  "00080023": "offset",
  "00080025": "offset",
  "00080030": "keep",
  "00080031": "keep",
  "00080032": "keep",
  "00080033": "keep",
  "00080035": "keep",
  "00080050": "remove",
  "00080080": "remove",
  "00080081": "remove",
  "00080082": "remove",
  "00080090": "remove",
  "00080092": "remove",
  "00080094": "remove",
  "00081010": "remove",
  "00081030": "remove",
  "0008103e": "remove",
  "00081040": "remove",
  "00081048": "remove",
  "00081050": "remove",
  "00081060": "remove",
  "00081070": "remove",
  "00081080": "remove",
  "00082111": "remove",
  "00100010": "remove",
  "00100020": "remove",
  "00100021": "remove",
  "00100030": "remove",
  "00100040": "keep",
  "00101000": "remove",
  "00101001": "remove",
  "00101010": "keep",
  "00101020": "keep",
  "00101030": "keep",
  "00101040": "remove",
  "00101090": "remove",
  "00102000": "remove",
  "00102110": "remove",
  "00102150": "remove",
  "00102152": "remove",
  "00102154": "remove",
  "00102160": "remove",
  "001021c0": "remove",
  "001021d0": "remove",
  "00102297": "remove",
  "00102299": "remove",
  "00104000": "remove",
  "00180010": "remove",
  "00181000": "remove",
  "00181030": "remove",
  "00200010": "remove",
  "00400006": "remove",
  "00401102": "remove",
  "00401104": "remove"
}'::jsonb,
       TRUE
WHERE NOT EXISTS (
  SELECT 1 FROM anon_profiles WHERE name = 'AI-Friendly' AND is_preset = TRUE
);

-- Research: AI-Friendly tag actions + base_profile='research' instructs the
-- anonymization engine to retain safe (non-identifying) private tags.
INSERT INTO anon_profiles (org_id, name, description, base_profile, tag_actions, is_preset)
SELECT NULL,
       'Research',
       'AI-Friendly plus non-identifying vendor private tags retained (DICOM 113100+113106+113108+113111)',
       'research',
       '{
  "00080020": "offset",
  "00080021": "offset",
  "00080022": "offset",
  "00080023": "offset",
  "00080025": "offset",
  "00080030": "keep",
  "00080031": "keep",
  "00080032": "keep",
  "00080033": "keep",
  "00080035": "keep",
  "00080050": "remove",
  "00080080": "remove",
  "00080081": "remove",
  "00080082": "remove",
  "00080090": "remove",
  "00080092": "remove",
  "00080094": "remove",
  "00081010": "remove",
  "00081030": "remove",
  "0008103e": "remove",
  "00081040": "remove",
  "00081048": "remove",
  "00081050": "remove",
  "00081060": "remove",
  "00081070": "remove",
  "00081080": "remove",
  "00082111": "remove",
  "00100010": "remove",
  "00100020": "remove",
  "00100021": "remove",
  "00100030": "remove",
  "00100040": "keep",
  "00101000": "remove",
  "00101001": "remove",
  "00101010": "keep",
  "00101020": "keep",
  "00101030": "keep",
  "00101040": "remove",
  "00101090": "remove",
  "00102000": "remove",
  "00102110": "remove",
  "00102150": "remove",
  "00102152": "remove",
  "00102154": "remove",
  "00102160": "remove",
  "001021c0": "remove",
  "001021d0": "remove",
  "00102297": "remove",
  "00102299": "remove",
  "00104000": "remove",
  "00180010": "remove",
  "00181000": "remove",
  "00181030": "remove",
  "00200010": "remove",
  "00400006": "remove",
  "00401102": "remove",
  "00401104": "remove"
}'::jsonb,
       TRUE
WHERE NOT EXISTS (
  SELECT 1 FROM anon_profiles WHERE name = 'Research' AND is_preset = TRUE
);

COMMIT;

-- -------------------------------------------------------------------------
-- Indexes — must run outside a transaction (CONCURRENTLY)
-- -------------------------------------------------------------------------

-- Routing rule evaluation: ordered scan by priority within org
CREATE INDEX CONCURRENTLY IF NOT EXISTS routing_rules_org_priority_idx
  ON routing_rules (org_id, priority)
  WHERE enabled = TRUE;

-- Overdue study detection: forwarded studies past their result_timeout
CREATE INDEX CONCURRENTLY IF NOT EXISTS studies_forwarded_updated_idx
  ON studies (updated_at)
  WHERE status = 'forwarded';

-- Routing metadata lookup
CREATE INDEX CONCURRENTLY IF NOT EXISTS studies_matched_destination_idx
  ON studies (matched_destination_id)
  WHERE matched_destination_id IS NOT NULL;
