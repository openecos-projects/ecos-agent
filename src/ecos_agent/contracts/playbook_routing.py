"""Stdlib-only diagnostic -> Playbook routing & tool-crash circuit breaker (L2.5 ecos-agent).

P1-N19: Loads the routing table from bundled package resources (`importlib.resources`) first so
zipapp / PyInstaller distributions always locate it, with repository-checkout fallback and
fail-closed A0 halt (`routing_table_unavailable`) if no resource is available.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

_RESOURCE_FILENAME = "diagnostic-playbook-routing.v1.json"
_REPO_ROUTING_PATH = Path(__file__).resolve().parents[3] / "contracts" / _RESOURCE_FILENAME


@dataclass(frozen=True)
class DiagnosticRouteDecision:
    code: str
    playbook_slug: str | None
    max_auto_tier: str
    automatic_allowed: bool
    halt_reason: str | None = None
    escalation_mode: str | None = None

    def as_dict(self) -> dict[str, Any]:
        routing = {
            "playbook": self.playbook_slug,
            "max_auto_tier": self.max_auto_tier,
            "automatic_allowed": self.automatic_allowed,
            "halt_reason": self.halt_reason,
            "escalation_mode": self.escalation_mode,
        }
        if self.halt_reason:
            routing["max_retries"] = 0
        return routing


def load_routing_table(path: Path | None = None) -> dict[str, Any]:
    """Load the diagnostic playbook routing table from an explicit path, bundled package data, or repo fallback."""
    if path is not None:
        return json.loads(path.read_text(encoding="utf-8"))
    try:
        bundled = resources.files("ecos_agent.contracts").joinpath(_RESOURCE_FILENAME)
        return json.loads(bundled.read_text(encoding="utf-8"))
    except Exception:
        pass
    if _REPO_ROUTING_PATH.is_file():
        return json.loads(_REPO_ROUTING_PATH.read_text(encoding="utf-8"))
    raise FileNotFoundError(
        f"Bundled routing resource {_RESOURCE_FILENAME} and fallback {_REPO_ROUTING_PATH} are unavailable"
    )


def route_diagnostic(
    record: Mapping[str, Any],
    *,
    table: Mapping[str, Any] | None = None,
) -> DiagnosticRouteDecision:
    """Resolve a canonical DiagnosticRecord v2 to a verified Playbook or fail-closed circuit-breaker halt."""
    code = str(record.get("code") or "")
    category = str(record.get("category") or "")
    raw_producer = record.get("producer")
    producer: Mapping[str, Any] = raw_producer if isinstance(raw_producer, Mapping) else {}
    rule_maturity = producer.get("rule_maturity")

    # Deterministic tool crashes ALWAYS trip the 0-retry circuit breaker (`stopped_tool_defect`).
    if category == "tool_crash" or code in {
        "tool.segfault",
        "tool.abort",
        "tool.bus_error",
        "tool.floating_point_exception",
        "tool.illegal_instruction",
    }:
        return DiagnosticRouteDecision(
            code=code,
            playbook_slug=None,
            max_auto_tier="A0",
            automatic_allowed=False,
            halt_reason="stopped_tool_defect",
            escalation_mode="manual_escalation",
        )

    if table is not None:
        cfg = table
    else:
        try:
            cfg = load_routing_table()
        except Exception:
            # P1-N19: Fail closed to A0 manual escalation whenever the routing table is missing/corrupt.
            return DiagnosticRouteDecision(
                code=code,
                playbook_slug=None,
                max_auto_tier="A0",
                automatic_allowed=False,
                halt_reason="routing_table_unavailable",
                escalation_mode="manual_escalation",
            )

    routes = cfg.get("routes", {})
    entry = routes.get(code) if isinstance(routes, Mapping) else None
    if not isinstance(entry, Mapping):
        # Unknown valid code -> preserve safely, never allow automatic execution (SPI-08).
        return DiagnosticRouteDecision(
            code=code,
            playbook_slug=None,
            max_auto_tier="A1",
            automatic_allowed=False,
        )

    max_tier = str(entry.get("max_auto_tier") or "A1")
    halt_reason = entry.get("halt_reason")
    # A summary alone does not establish the producer's rule maturity.
    if rule_maturity != "canonical" and max_tier in {"A2", "A3"}:
        max_tier = "A1"
    auto_ok = halt_reason is None and max_tier in {"A2", "A3"}
    return DiagnosticRouteDecision(
        code=code,
        playbook_slug=entry.get("playbook"),
        max_auto_tier=max_tier,
        automatic_allowed=auto_ok,
        halt_reason=str(halt_reason) if halt_reason else None,
        escalation_mode=str(entry["escalation_mode"]) if entry.get("escalation_mode") else None,
    )
