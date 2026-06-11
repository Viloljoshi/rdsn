"""RadiantShield edge CLI — bulk import/export and relay agent.

A hospital-side tool that bridges the local PACS to the RadiantShield platform:

* bulk-imports DICOM (filesystem / migration dumps) via C-STORE,
* bulk-exports completed studies back to the PACS or to disk,
* runs an optional resident agent that catches live PACS pushes and relays
  re-identified results back to the PACS,
* provides light provisioning + connectivity checks (`doctor`).

The package talks only to the gateway HTTP API and to DICOM nodes; it never
touches the platform's internal datastores. See the project plan and README.
"""

__version__ = "0.1.0"
