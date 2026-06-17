-- Migration 012: email-based accounts + invite flow
-- Users are now invited by email and set their own password via a tokened link.
-- Adds email, display_name, status (active|pending), and invite token fields,
-- and makes password_hash nullable (pending users have no password yet).
-- Safe to run on existing volumes; idempotent.

ALTER TABLE users
  ADD COLUMN IF NOT EXISTS email             TEXT,
  ADD COLUMN IF NOT EXISTS display_name      TEXT,
  ADD COLUMN IF NOT EXISTS status            TEXT NOT NULL DEFAULT 'active',
  ADD COLUMN IF NOT EXISTS invite_token      TEXT,
  ADD COLUMN IF NOT EXISTS invite_expires_at TIMESTAMPTZ;

-- Pending (invited) users have no password until they accept.
ALTER TABLE users ALTER COLUMN password_hash DROP NOT NULL;

ALTER TABLE users DROP CONSTRAINT IF EXISTS users_status_check;
ALTER TABLE users ADD CONSTRAINT users_status_check CHECK (status IN ('active', 'pending'));

CREATE INDEX IF NOT EXISTS idx_users_invite_token ON users (invite_token);
CREATE INDEX IF NOT EXISTS idx_users_email ON users (email);

-- Backfill email for pre-existing accounts so email-login works.
UPDATE users SET email = 'admin@radiantshield.local'    WHERE username = 'admin'    AND (email IS NULL OR email = '');
UPDATE users SET email = 'readonly@radiantshield.local' WHERE username = 'readonly' AND (email IS NULL OR email = '');
UPDATE users SET email = username WHERE email IS NULL;
