"""Add the restore_engine service root to sys.path so `restore_engine` is importable."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
