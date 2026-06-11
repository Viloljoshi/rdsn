"""Make the package importable without an editable install and isolate CLI
state into a tmp ``RS_HOME`` so tests never touch a real ~/.radiantshield."""

import sys
from pathlib import Path

import pytest

# Insert the package root so `import radiantshield_cli` works under plain pytest.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture()
def rs_home(tmp_path, monkeypatch):
    home = tmp_path / "rshome"
    monkeypatch.setenv("RS_HOME", str(home))
    # Clear env overrides that could leak from the developer's shell.
    for var in (
        "RS_GATEWAY_URL", "RS_USERNAME", "RS_PASSWORD", "RS_SCP_HOST", "RS_SCP_PORT",
        "RS_SCP_AE", "RS_PACS_HOST", "RS_PACS_PORT", "RS_PACS_AE", "RS_EDGE_AE",
    ):
        monkeypatch.delenv(var, raising=False)
    return home
