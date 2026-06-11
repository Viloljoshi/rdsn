"""PyInstaller entry script.

PyInstaller freezes a *script*, not a console-entry-point, so this tiny launcher
just invokes the Typer app. Build with `make cli-binary` (see the Makefile),
which uses `--collect-all pydicom --collect-all pynetdicom` so their data files
and dynamically-referenced submodules are bundled into the single-file binary.
"""

from radiantshield_cli.__main__ import app

if __name__ == "__main__":
    app()
