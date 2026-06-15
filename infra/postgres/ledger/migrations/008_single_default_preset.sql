-- Migration 008: Converge to a single "Default" preset profile.
--
-- The anonymisation engine now applies the FULL PS3.15 Table E.1-1 Basic
-- Confidentiality Profile (~600 attributes) as its baseline, so per-profile
-- tag_actions are only *overrides*. The old three presets (Strict / AI-Friendly
-- / Research) carried large explicit remove-lists that are now redundant.
--
-- This migration:
--   1. Renames the 'Strict' preset to 'Default' and clears its overrides
--      (preserving its id, so any routing_rules.profile_id pointing at it keep
--      working). If 'Default' somehow already exists, Strict is just removed.
--   2. Deletes the 'AI-Friendly' and 'Research' presets. routing_rules.profile_id
--      is ON DELETE SET NULL, so rules referencing them fall back to the default
--      anonymisation (no dangling references).
--
-- Custom (non-preset) profiles are untouched. Idempotent.

-- Step 1: Strict → Default (only if a Default preset does not already exist).
UPDATE anon_profiles
   SET name = 'Default',
       description = 'PS3.15 Basic Confidentiality Profile — full ~600-tag de-identification applied by the engine (DICOM 113100). No overrides.',
       base_profile = 'strict',
       tag_actions = '{}'::jsonb
 WHERE name = 'Strict'
   AND is_preset = TRUE
   AND NOT EXISTS (
     SELECT 1 FROM anon_profiles WHERE name = 'Default' AND is_preset = TRUE
   );

-- Step 2: Remove the now-retired presets (FKs SET NULL via the schema).
DELETE FROM anon_profiles
 WHERE is_preset = TRUE
   AND name IN ('Strict', 'AI-Friendly', 'Research');

-- Step 3: Safety net — if neither Strict nor Default existed (unusual), seed Default.
INSERT INTO anon_profiles (org_id, name, description, base_profile, tag_actions, is_preset)
SELECT NULL,
       'Default',
       'PS3.15 Basic Confidentiality Profile — full ~600-tag de-identification applied by the engine (DICOM 113100). No overrides.',
       'strict',
       '{}'::jsonb,
       TRUE
WHERE NOT EXISTS (
  SELECT 1 FROM anon_profiles WHERE name = 'Default' AND is_preset = TRUE
);
