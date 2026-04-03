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

  CONSTRAINT studies_org_study_uniq UNIQUE (org_id, study_instance_uid),
  CONSTRAINT studies_status_check CHECK (
    status IN (
      'receiving',
      'received',
      'anonymising',
      'anonymised',
      'delivered',
      'restoring',
      'restored'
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
