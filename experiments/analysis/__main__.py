"""Console entry point: ``python3 -m analysis``.

``python3 -m analysis.report`` also works, but re-imports ``report`` under
``__main__`` after the package has already imported it, which CPython warns
about. This module is the clean entry point, so the documented command has no
warning attached to it.
"""

from __future__ import annotations

import sys

from .report import main

if __name__ == "__main__":
    sys.exit(main())
