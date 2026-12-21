"""PyInstaller entry point: the same as running ``saltybet``."""

from saltybet_web.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main())
