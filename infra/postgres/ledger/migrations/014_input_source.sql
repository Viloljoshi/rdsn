-- Migration 014: record how each study was ingested at the edge.
-- "pacs" (C-STORE from a PACS) or "local" (watched folder). Lets the dashboard
-- tailor the pipeline — local-mode studies have no "Returned to PACS" stage.
-- Safe to run on existing databases — IF NOT EXISTS prevents errors on re-run.

ALTER TABLE studies ADD COLUMN IF NOT EXISTS input_source TEXT;
