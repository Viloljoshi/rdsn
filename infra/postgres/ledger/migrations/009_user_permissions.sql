-- Migration 009: granular per-action permissions for users
-- Adds a `permissions` array so non-admin accounts can be granted specific
-- capabilities (e.g. destinations:create, profiles:edit) instead of only the
-- coarse admin/readonly split. Admin role implies all permissions.
-- Safe to run on existing volumes; idempotent.

ALTER TABLE users
  ADD COLUMN IF NOT EXISTS permissions TEXT[] NOT NULL DEFAULT '{}';
