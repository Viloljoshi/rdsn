"""Add the dicom_scp service root to sys.path so `dicom_scp` is importable.

See services/gateway/conftest.py for the rationale.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
