"""Stdlib-only diagnostic -> Playbook routing & tool-crash circuit breaker (L2.5 ecos-agent)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_CONTRACTS_DIR = Path(__file__).resolve().parents[3] / "contracts"
_ROUTING_PATH = _CONTRACTS_DIR / "diagnostic-playbook-routing.v1.json"


@dataclass(frozen=True)
class DiagnosticRouteDecision:
    code: str
    playbook_slug: str | None
    max_auto_tier: str
    automatic_allowed: bool
    halt_reason: str | None = None
    escalation_mode: str | None = None


def load_routing_table(path: Path = _ROUTING_PATH) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def route_diagnostic(
    record: Mapping[str, Any],
    *,
    table: Mapping[str, Any] | None = None,
) -> DiagnosticRouteDecision:
    """Resolve a canonical DiagnosticRecord v2 to a verified Playbook or circuit-breaker halt."""
    cfg = table if table is not None else load_routing_table()
    code = str(record.get("code") or "")
    category = str(record.get("category") or "")
    producer = record.get("producer") if isinstance(record.get("producer"), Mapping) else {}
    rule_maturity = str(producer.get("rule_maturity") or "canonical")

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

    is_experimental = rule_maturity == "experimental"
    max_tier = str(entry.get("max_auto_tier") or "A1")
    halt_reason = entry.get("halt_reason")
    auto_ok = (not is_experimental) and (halt_reason is None) and max_tier in {"A2", "A3"}
    return DiagnosticRouteDecision(
        code=code,
        playbook_slug=entry.get("playbook"),
        max_auto_tier="A1" if is_experimental else max_tier,
        automatic_allowed=auto_ok,
        halt_reason=str(halt_reason) if halt_reason else None,
        escalation_mode=str(entry["escalation_mode"]) if entry.get("escalation_mode") else None,
    )
