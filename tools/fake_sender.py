"""Stream a test H.264 video to the desktop app using the PhoneMirror protocol.

Lets you test the desktop app without a phone. Implemented in Phase 1:

* generates a moving test pattern with PyAV (or reads an existing .h264 file),
* performs the handshake from docs/PROTOCOL.md,
* sends VIDEO_CONFIG, then VIDEO_FRAME packets in real time with keyframe flags,
* answers ``request_keyframe`` and ``ping``.

Planned usage::

    python tools/fake_sender.py --host 127.0.0.1 --port 47800 --seconds 10
"""

from __future__ import annotations

import sys


def main() -> int:
    """Entry point. Not implemented until Phase 1."""
    print("fake_sender: not implemented yet (Phase 1).", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
