"""Compatibility re-export for diagnostic -> Playbook routing (authoritative module lives in ecos_agent.contracts)."""

from __future__ import annotations

from ecos_agent.contracts.playbook_routing import (
    DiagnosticRouteDecision,
    load_routing_table,
    route_diagnostic,
)

__all__ = [
    "DiagnosticRouteDecision",
    "load_routing_table",
    "route_diagnostic",
]
