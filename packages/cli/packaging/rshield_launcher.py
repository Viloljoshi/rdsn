"""PyInstaller entry script.

PyInstaller freezes a *script*, not a console-entry-point, so this tiny launcher
just invokes the Typer app. Build with `make cli-binary` (see the Makefile),
which uses `--collect-all pydicom --collect-all pynetdicom` so their data files
and dynamically-referenced submodules are bundled into the single-file binary.
"""

import sys

# Force UTF-8 stdout/stderr before any output. The CLI prints Rich glyphs (✓ ✗ ▸ …);
# on a legacy Windows console (cp1252/charmap) encoding those raises
# UnicodeEncodeError and crashes the command (e.g. `selftest-pixels`, the agent's
# startup banner). errors="replace" keeps output flowing even on odd code pages.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 — older/redirected streams may lack reconfigure
        pass

from radiantshield_cli.__main__ import run  # noqa: E402 — must follow the UTF-8 reconfigure

if __name__ == "__main__":
    run()
