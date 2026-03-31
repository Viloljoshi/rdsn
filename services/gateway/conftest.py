"""Add the gateway service root to sys.path so `app` is importable.

When pytest runs from the workspace root, `services/gateway/` is not on
sys.path, so `from app.main import create_app` would fail. This conftest
inserts the service root so tests can use the same import path that the
Dockerfile and uvicorn CMD use (`app.main:app` from WORKDIR=/app).
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
