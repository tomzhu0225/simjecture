"""Modular CLI subcommand handlers and parser builders."""

from __future__ import annotations

from .domains import (
    _diagnose_domain,
    _domains,
    _evolve_domain,
    _solve_domain,
    _template_domain,
    configure_domain_parsers,
)
from .legacy_campaigns import (
    _benchmark,
    _campaign,
    _orchestrate,
    _ReplayOnlyCompletionClient,
    _research,
    _schemas,
    _search,
    _verify_package,
    configure_legacy_parsers,
)
from .runtime import (
    _corrective_audit,
    _doctor,
    _install,
    _pause,
    _public_server,
    _resume,
    _status,
    _steer,
    _watch,
    _web,
    configure_runtime_parsers,
)

__all__ = [
    "_ReplayOnlyCompletionClient",
    "_benchmark",
    "_campaign",
    "_corrective_audit",
    "_diagnose_domain",
    "_doctor",
    "_domains",
    "_evolve_domain",
    "_install",
    "_orchestrate",
    "_pause",
    "_public_server",
    "_research",
    "_resume",
    "_schemas",
    "_search",
    "_solve_domain",
    "_status",
    "_steer",
    "_template_domain",
    "_verify_package",
    "_watch",
    "_web",
    "configure_domain_parsers",
    "configure_legacy_parsers",
    "configure_runtime_parsers",
]
