"""Add the ai_vendor_simulator service root to sys.path so `ai_vendor_simulator` is importable."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
