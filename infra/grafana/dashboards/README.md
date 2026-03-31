# Grafana Dashboards

Dashboard JSON files go here (provisioned via the file provider in Phase 10).

Each dashboard JSON file in this directory is automatically loaded by Grafana
on startup via the provisioning configuration in:
  infra/grafana/provisioning/dashboards/provider.yaml

Phase 10 will add:
  - system-health.json     — service health, error rates, latency p50/p95/p99
  - tenant-billing.json    — per-tenant study counts and storage (dicom_studies_anonymised_total)

