"""Entry point for the PhoneMirror desktop app."""

from __future__ import annotations

import argparse
import logging
import sys
import threading
from collections.abc import Sequence
from logging.handlers import RotatingFileHandler
from types import TracebackType

from mirror import __version__
from mirror.config import APP_NAME, DEFAULT_PORT, Config, log_dir

log = logging.getLogger("mirror")


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser."""
    parser = argparse.ArgumentParser(prog="phonemirror", description=f"{APP_NAME} desktop receiver")
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=f"TCP port to listen on for this run (default: the port in the settings, initially {DEFAULT_PORT})",
    )
    parser.add_argument(
        "--host", default="0.0.0.0", help="address to listen on (default 0.0.0.0, all interfaces)"
    )
    parser.add_argument("--debug", action="store_true", help="write debug-level logs")
    return parser


def setup_logging(debug: bool = False) -> None:
    """Log to ``%APPDATA%\\PhoneMirror\\logs\\phonemirror.log`` (rotating) and to stderr."""
    formatter = logging.Formatter("%(asctime)s %(levelname)-7s %(threadName)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if debug else logging.INFO)
    if sys.stderr is not None:  # None in the packaged, windowed .exe
        console = logging.StreamHandler()
        console.setFormatter(formatter)
        root.addHandler(console)
    try:
        folder = log_dir()
        folder.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            folder / "phonemirror.log", maxBytes=1_000_000, backupCount=5, encoding="utf-8"
        )
    except OSError as exc:
        log.warning("cannot write log files, logging to the console only: %s", exc)
    else:
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)

    def log_uncaught(kind: type[BaseException], value: BaseException, tb: TracebackType | None) -> None:
        log.critical("uncaught exception", exc_info=(kind, value, tb))

    def log_uncaught_in_thread(args: threading.ExceptHookArgs) -> None:
        if args.exc_value is not None:
            log.critical(
                "uncaught exception in thread %s",
                args.thread.name if args.thread else "?",
                exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
            )

    sys.excepthook = log_uncaught
    threading.excepthook = log_uncaught_in_thread


def main(argv: Sequence[str] | None = None) -> int:
    """Run the app and return a process exit code."""
    args = build_parser().parse_args(argv)
    setup_logging(args.debug)
    log.info("%s %s starting", APP_NAME, __version__)

    # Imported here so that --help and --version work without loading Qt.
    from PySide6.QtWidgets import QApplication

    from mirror.ui.main_window import MainWindow

    app = QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    config = Config.load()
    port = args.port if args.port is not None else config.port
    window = MainWindow(port=port, host=args.host, config=config)
    window.show()
    code = app.exec()
    log.info("%s exiting with code %d", APP_NAME, code)
    return code


if __name__ == "__main__":
    sys.exit(main())
