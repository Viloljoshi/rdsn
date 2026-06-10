-- Alias Ledger Database — Phase 2 (demo scope)
-- Runs once on first container start via docker-entrypoint-initdb.d.
-- Destroy volume to re-run: make destroy FORCE=1 && make up

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- -------------------------------------------------------------------------
-- studies
--   Single source of truth for pipeline status. Created by the DICOM SCP
--   on first C-STORE receive; updated by all downstream services.
--   Uses upsert on (org_id, study_instance_uid) for idempotency.
-- -------------------------------------------------------------------------
CREATE TABLE studies (
  id                   BIGSERIAL PRIMARY KEY,
  org_id               TEXT        NOT NULL,
  study_instance_uid   TEXT        NOT NULL,
  alias_id             UUID,
  alias_study_uid      TEXT,
  status               TEXT        NOT NULL,
  files_received       INTEGER     NOT NULL DEFAULT 0,
  last_file_received_at TIMESTAMPTZ,
  source_ae_title      TEXT,
  source_host          TEXT,
  source_port          INTEGER,
  sha256_original      TEXT,
  sha256_anonymised    TEXT,
  sha256_restored      TEXT,
  created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at           TIMESTAMPTZ NOT NULL DEFAULT now(),

  -- Routing metadata — extracted during C-STORE ingestion for rule evaluation
  modality               TEXT,
  body_part_examined     TEXT,
  study_description      TEXT,
  referring_physician    TEXT,
  institution_name       TEXT,
  matched_rule_id        INTEGER,  -- FK added after routing_rules is created below
  matched_destination_id INTEGER,  -- FK added after ai_destinations is created below

  CONSTRAINT studies_org_study_uniq UNIQUE (org_id, study_instance_uid),
  CONSTRAINT studies_status_check CHECK (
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
  )
);

-- Auto-update updated_at on every row change.
CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
  NEW.updated_at = now();
  RETURN NEW;
END;
$$;

CREATE TRIGGER studies_updated_at
  BEFORE UPDATE ON studies
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE INDEX studies_org_status_idx        ON studies (org_id, status);
CREATE INDEX studies_alias_id_idx          ON studies (alias_id)          WHERE alias_id IS NOT NULL;
CREATE INDEX studies_alias_study_uid_idx   ON studies (alias_study_uid)   WHERE alias_study_uid IS NOT NULL;
CREATE INDEX idx_studies_study_instance_uid ON studies (study_instance_uid);

-- -------------------------------------------------------------------------
-- alias_mappings
--   PHI ↔ alias_id mapping encrypted with AES-256-GCM per org_id.
--   Written by the Anonymisation Engine via the Secure Ledger service.
--   Nonce is stored alongside ciphertext — required for GCM decryption.
-- -------------------------------------------------------------------------
CREATE TABLE alias_mappings (
  alias_id     UUID        PRIMARY KEY,
  org_id       TEXT        NOT NULL,
  encrypted_phi BYTEA      NOT NULL,
  nonce        BYTEA       NOT NULL,
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX alias_mappings_org_id_idx ON alias_mappings (org_id);

-- -------------------------------------------------------------------------
-- platform_settings
--   Runtime-configurable key/value store for platform settings.
--   Seeded by the gateway on startup from environment variables.
-- -------------------------------------------------------------------------
CREATE TABLE platform_settings (
  key        TEXT        PRIMARY KEY,
  value      TEXT        NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE OR REPLACE FUNCTION set_platform_settings_updated_at()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
  NEW.updated_at = now();
  RETURN NEW;
END;
$$;

CREATE TRIGGER platform_settings_updated_at
  BEFORE UPDATE ON platform_settings
  FOR EACH ROW EXECUTE FUNCTION set_platform_settings_updated_at();

-- -------------------------------------------------------------------------
-- anon_profiles — configurable anonymization profiles (PS3.15, R7-R10)
-- -------------------------------------------------------------------------
CREATE TABLE anon_profiles (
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

CREATE TRIGGER anon_profiles_updated_at
  BEFORE UPDATE ON anon_profiles
  FOR EACH ROW EXECUTE FUNCTION set_anon_profiles_updated_at();

-- -------------------------------------------------------------------------
-- ai_destinations — AI vendor endpoint configurations (R15-R16)
-- -------------------------------------------------------------------------
CREATE TABLE ai_destinations (
  id                        SERIAL       PRIMARY KEY,
  org_id                    TEXT         NOT NULL,
  name                      TEXT         NOT NULL,
  protocol                  TEXT         NOT NULL
                              CHECK (protocol IN ('dicomweb', 'cstore')),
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

CREATE TRIGGER ai_destinations_updated_at
  BEFORE UPDATE ON ai_destinations
  FOR EACH ROW EXECUTE FUNCTION set_ai_destinations_updated_at();

-- -------------------------------------------------------------------------
-- routing_rules — declarative tag-based routing to AI destinations (R1-R6)
-- -------------------------------------------------------------------------
CREATE TABLE routing_rules (
  id             SERIAL      PRIMARY KEY,
  org_id         TEXT        NOT NULL,
  name           TEXT        NOT NULL,
  priority       INTEGER     NOT NULL,
  destination_id INTEGER     REFERENCES ai_destinations(id) ON DELETE SET NULL,
  profile_id     INTEGER     REFERENCES anon_profiles(id)   ON DELETE SET NULL,
  conditions               JSONB       NOT NULL DEFAULT '[]',
  enabled                  BOOLEAN     NOT NULL DEFAULT TRUE,
  assurance_enabled        BOOLEAN     NOT NULL DEFAULT FALSE,
  assurance_alert_webhook  TEXT,
  result_return_enabled    BOOLEAN     NOT NULL DEFAULT TRUE,
  result_return_ae_override JSONB,
  created_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (org_id, priority)
);

CREATE OR REPLACE FUNCTION set_routing_rules_updated_at()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
  NEW.updated_at = now();
  RETURN NEW;
END;
$$;

CREATE TRIGGER routing_rules_updated_at
  BEFORE UPDATE ON routing_rules
  FOR EACH ROW EXECUTE FUNCTION set_routing_rules_updated_at();

-- Add FK constraints for routing metadata columns on studies
-- (tables must exist before constraints can be added)
ALTER TABLE studies
  ADD CONSTRAINT studies_matched_rule_fk
    FOREIGN KEY (matched_rule_id) REFERENCES routing_rules(id) ON DELETE SET NULL,
  ADD CONSTRAINT studies_matched_destination_fk
    FOREIGN KEY (matched_destination_id) REFERENCES ai_destinations(id) ON DELETE SET NULL;

-- Routing rule evaluation index
CREATE INDEX routing_rules_org_priority_idx
  ON routing_rules (org_id, priority)
  WHERE enabled = TRUE;

-- Overdue study detection
CREATE INDEX studies_forwarded_updated_idx
  ON studies (updated_at)
  WHERE status = 'forwarded';

CREATE INDEX studies_matched_destination_idx
  ON studies (matched_destination_id)
  WHERE matched_destination_id IS NOT NULL;

-- -------------------------------------------------------------------------
-- Seed built-in preset anonymization profiles (R10)
--
-- These must be present on every fresh install (make destroy && make up).
-- The same data is seeded by migration 004 for existing volumes.
-- WHERE NOT EXISTS guards make both paths idempotent.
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


-- ── Edge enrollment: revocation list (migration 008) ────────────────────────
-- Enrolled edge nodes authenticate with a long-lived edge JWT (aud="edge").
-- require_edge checks this table to cut off a decommissioned/compromised edge.
CREATE TABLE IF NOT EXISTS edge_revocations (
    edge_id    TEXT        PRIMARY KEY,
    org_id     TEXT        NOT NULL,
    reason     TEXT,
    revoked_at TIMESTAMPTZ NOT NULL DEFAULT now()
);


-- ── Edge-origin flag on studies (migration 009) ─────────────────────────────
-- Marks studies anonymised+vaulted by an edge node (study_instance_uid = alias UID,
-- no alias_mappings row). The result pipeline branches on edge_id so central never
-- attempts re-identification for these studies.
ALTER TABLE studies
    ADD COLUMN IF NOT EXISTS edge_id TEXT;
CREATE INDEX IF NOT EXISTS idx_studies_edge_id
    ON studies (edge_id) WHERE edge_id IS NOT NULL;
