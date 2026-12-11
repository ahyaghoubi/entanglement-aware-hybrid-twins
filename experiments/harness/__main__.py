"""Console entry point: ``python3 -m harness <command> [options]``.

Two commands, both thin delegations:

    python3 -m harness run       --matrix ... --seed 42 [--dry-run]
    python3 -m harness preflight [--report-only] [--json]

``python3 -m harness.run`` and ``python3 -m harness.preflight`` still work, but
they re-import a module the package has already imported, which CPython warns
about; this entry point is the clean, documented one.
"""

from __future__ import annotations

import sys
from typing import Sequence

from . import preflight, run

_COMMANDS = {
    "run": run.main,
    "preflight": preflight.main,
}

_USAGE = (
    "usage: python3 -m harness <command> [options]\n\n"
    "commands:\n"
    "  run         expand the run matrix and execute (or, with --dry-run, simulate) the campaign\n"
    "  preflight   run the machine-state preflight checks and print the report\n\n"
    "Pass --help after a command for its own options.\n"
)


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        sys.stdout.write(_USAGE)
        return 0 if args else 2
    command, rest = args[0], args[1:]
    handler = _COMMANDS.get(command)
    if handler is None:
        sys.stderr.write(f"unknown command {command!r}\n\n{_USAGE}")
        return 2
    return handler(rest)


if __name__ == "__main__":
    sys.exit(main())
