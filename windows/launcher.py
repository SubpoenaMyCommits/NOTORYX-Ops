"""
NOTORYX Ops Windows launcher.

PyInstaller entry point.  Bundled into NOTORYX-Ops.exe by the CI pipeline.
Run with --open so the dashboard opens automatically in the default browser.
"""

import sys

from notoryx_ops.__main__ import main

if __name__ == "__main__":
    sys.exit(main(["run", "--open"]))
