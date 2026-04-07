-- Migration 003: add source PACS connection columns to studies table.
-- Safe to run on existing databases — IF NOT EXISTS prevents errors on re-run.

ALTER TABLE studies ADD COLUMN IF NOT EXISTS source_ae_title TEXT;
ALTER TABLE studies ADD COLUMN IF NOT EXISTS source_host TEXT;
ALTER TABLE studies ADD COLUMN IF NOT EXISTS source_port INTEGER;
