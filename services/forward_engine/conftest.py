"""Add the forward_engine service root to sys.path so `forward_engine` is importable."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
