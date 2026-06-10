"""Add the edge_agent service root to sys.path so `edge_agent` is importable.

See services/anon_engine/conftest.py for the rationale (uv workspace members are
not editable-installed for tests; each member inserts its own root on sys.path).
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
