"""Python-version guard for the skill's CLI entry script.

The CLI needs Python 3.10+ (the command modules and helpers
rely on newer stdlib behavior). Without a guard, starting a CLI with an
older python3 dies the moment Python tries to *compile* a module deep in the
call chain (e.g. a command module imported well after the entry script
starts) that happens to use newer syntax — a confusing SyntaxError pointing
at unrelated code, instead of a clear "you need a newer Python" message.

``require()`` must run as the very first statement in the entry script —
before importing ``venv_bootstrap`` or anything else — so it can report a
too-old interpreter before any later import has a chance to trip a
SyntaxError of its own. That only works because this module, and the top of
the entry script up to its ``require()`` call, are kept free of *any*
syntax newer than ancient Python 3 (no f-strings, no walrus, no ``X | Y``
annotations, no match statements): a syntax the running interpreter cannot
even parse would raise before a single line of this guard executes.
"""

import sys

MINIMUM_VERSION = (3, 10)


def require(label, minimum=MINIMUM_VERSION):
    """Exit with a clear message if running under an older Python than ``minimum``.

    ``label`` is the CLI name (e.g. "matrix"), used in the error message. Does
    nothing (returns) once the running interpreter meets ``minimum``.
    """
    if sys.version_info[:2] >= minimum:
        return
    running = "%d.%d.%d" % sys.version_info[:3]
    needed = ".".join(str(part) for part in minimum)
    sys.stderr.write(
        "%s: requires Python %s+, but this is running under Python %s (%s).\n"
        "Install Python %s or newer and re-run.\n"
        % (label, needed, running, sys.executable, needed)
    )
    sys.exit(1)
