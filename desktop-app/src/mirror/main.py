"""Entry point for the PhoneMirror desktop app.

Phase 0: argument parsing only. Phase 1 starts the Qt application, the TCP
server and the live preview from here.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from mirror import __version__
from mirror.config import APP_NAME, DEFAULT_PORT


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser."""
    parser = argparse.ArgumentParser(prog="phonemirror", description=f"{APP_NAME} desktop receiver")
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=f"TCP port to listen on (default: saved setting, else {DEFAULT_PORT})",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the app and return a process exit code."""
    build_parser().parse_args(argv)
    print(f"{APP_NAME} {__version__}: scaffold only. The receiver UI arrives in Phase 1.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
