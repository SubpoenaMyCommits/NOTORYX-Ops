"""
NOTORYX Ops Windows launcher.

PyInstaller entry point, bundled into "NOTORYX Ops.exe" by the release build.
Double-clicked, it starts the station and opens the dashboard in the default browser.
Given arguments, it passes them straight through (so --version and the other commands work).
"""

import sys

from notoryx_ops.__main__ import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:] or ["run", "--open"]))
