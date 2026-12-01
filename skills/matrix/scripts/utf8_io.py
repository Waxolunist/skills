"""Force UTF-8 on the standard streams.

CLIs print JSON with ``ensure_ascii=False`` and read piped stdin. On native
Windows the pipe encoding is the ANSI code page (cp1252), so emoji/umlauts raise
UnicodeEncodeError and piped UTF-8 input is mis-decoded. Call
``ensure_utf8_stdio()`` first thing in every CLI entry point.

stdout is also switched to line buffering so progress lines reach a piped
reader (agent harness) immediately, in order with stderr, and survive a kill.
"""

import sys


def ensure_utf8_stdio() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:  # replaced by a non-TextIOWrapper (tests, capture)
            continue
        try:
            if stream is sys.stdin:
                reconfigure(encoding="utf-8")
            elif stream is sys.stdout:
                reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
            else:
                reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass
