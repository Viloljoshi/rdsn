"""RadiantShield Edge Agent.

A long-running node + CLI installed inside a client's secure network. It bulk-ingests
DICOM from a folder, anonymises and vaults PHI **locally**, forwards only de-identified
studies to the central platform, and polls (outbound-only) for AI results which it
re-identifies locally and delivers to a local PACS.
"""
