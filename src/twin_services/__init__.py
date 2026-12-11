"""Sample Twin Services: CloudEvent sinks illustrating KTWIN's Twin Service
pattern for this thesis (docs/design.md, ADR-0005).

Modules
-------
echo_service     Minimal state-update sink: does configurable simulated
                 work, updates in-memory twin state, and emits a response
                 CloudEvent carrying ``execmillis`` so the ODTE Collector can
                 populate ``t_exec`` in ADR-0005 Eq. (2).
anomaly_service  Optional D4 showcase: dependency-free online anomaly
                 detection over a twin's own recent values (a lightweight
                 statistical detector, explicitly not a trained ML model --
                 see its module docstring).

Runtime code is standard-library only, depending only on ``ktwin_common``.
"""

from __future__ import annotations

__all__ = ["anomaly_service", "echo_service"]

__version__ = "0.1.0"
