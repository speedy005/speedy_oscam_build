"""Standalone module entry point."""

import sys

from app.launcher import main


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
