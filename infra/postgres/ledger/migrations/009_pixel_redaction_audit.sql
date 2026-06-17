-- Migration 009: Burnt-in pixel-redaction audit columns on studies.
--
-- The edge can now black out PHI burned into the image pixels (PaddleOCR +
-- Presidio + OpenCV). It reports a NON-PHI audit of that pass — whether it ran
-- and how many text regions were redacted. No pixel content is ever stored.
--
-- Idempotent (IF NOT EXISTS); safe on existing volumes.

ALTER TABLE studies
  ADD COLUMN IF NOT EXISTS pixel_pass_ran        BOOLEAN,
  ADD COLUMN IF NOT EXISTS pixel_regions_redacted INTEGER;
