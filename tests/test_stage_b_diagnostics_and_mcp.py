"""Stage B tests for ecos-agent MCP 2025-06-18 negotiation, v2 diagnostics preservation, and playbook routing."""

from __future__ import annotations

import io
import json
from pathlib import Path

from ecos_agent.adapters.ecc_backend.diagnostics import failure_record
from ecos_agent.knowledge.playbook_routing import load_routing_table, route_diagnostic
from ecos_agent.protocol.server import Server
from ecos_agent.protocol.stdio import serve


def test_mcp_2025_06_18_rejects_batch_with_minus_32600() -> None:
    server = Server(None)  # type: ignore[arg-type]
    init_req = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18"},
        }
    )
    batch_req = json.dumps(
        [
            {"jsonrpc": "2.0", "id": 2, "method": "ping", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "ping", "params": {}},
        ]
    )
    source = io.BytesIO((init_req + "\n" + batch_req + "\n").encode("utf-8"))
    sink = io.BytesIO()
    serve(source, sink, server.dispatch)

    lines = [
        json.loads(line) for line in sink.getvalue().decode("utf-8").splitlines() if line.strip()
    ]
    assert len(lines) == 2
    assert lines[0]["result"]["protocolVersion"] == "2025-06-18"
    assert lines[1]["error"]["code"] == -32600


def test_failure_record_preserves_diagnostic_v2_fields() -> None:
    rec = failure_record(
        {
            "failure": {
                "schema_version": 2,
                "occurrence_id": "diag_abc123456789",
                "fingerprint": "v2:0123456789abcdef0123456789abcdef",
                "category": "tool_crash",
                "code": "tool.segfault",
                "confidence": "confirmed",
                "origin": "runtime_fact",
                "summary": "ecc-placeopt crashed with SIGSEGV",
                "termination_refs": ["term_1"],
                "facts": {"signal": 11},
                "repro_ref": ".quarantine/att_1/repro/repro-manifest.v1.json",
            }
        }
    )
    assert rec["occurrence_id"] == "diag_abc123456789"
    assert rec["fingerprint"] == "v2:0123456789abcdef0123456789abcdef"
    assert rec["termination_refs"] == ["term_1"]
    assert rec["facts"] == {"signal": 11}
    assert rec["repro_ref"] == ".quarantine/att_1/repro/repro-manifest.v1.json"


def test_playbook_routing_foreign_keys_and_tool_crash_circuit_breaker() -> None:
    contracts_dir = Path(__file__).resolve().parents[1] / "contracts"
    mcp_contract = json.loads((contracts_dir / "mcp_contract.v1.json").read_text(encoding="utf-8"))
    published_slugs = {pb["slug"] for pb in mcp_contract["playbooks"]}

    table = load_routing_table()
    for code, entry in table["routes"].items():
        pb = entry.get("playbook")
        if pb is not None:
            assert pb in published_slugs, f"Route {code} points to unknown playbook slug {pb!r}"

    # Tool crash triggers stopped_tool_defect with 0 automatic retries
    crash_dec = route_diagnostic(
        {
            "code": "tool.segfault",
            "category": "tool_crash",
            "producer": {"rule_maturity": "canonical"},
        }
    )
    assert crash_dec.halt_reason == "stopped_tool_defect"
    assert crash_dec.automatic_allowed is False
    assert crash_dec.max_auto_tier == "A0"

    # Experimental rule disables automatic_allowed even for known code
    exp_dec = route_diagnostic(
        {
            "code": "placement.area_or_density_infeasible",
            "category": "domain_gate",
            "producer": {"rule_maturity": "experimental"},
        }
    )
    assert exp_dec.playbook_slug == "placement_and_congestion"
    assert exp_dec.automatic_allowed is False


def test_playbook_routing_fails_closed_a0_when_resource_unavailable(monkeypatch) -> None:
    import ecos_agent.contracts.playbook_routing as pr

    monkeypatch.setattr(
        pr,
        "load_routing_table",
        lambda _path=None: (_ for _ in ()).throw(FileNotFoundError("missing")),
    )
    dec = route_diagnostic(
        {"code": "placement.area_or_density_infeasible", "category": "domain_gate"}
    )
    assert dec.max_auto_tier == "A0"
    assert dec.automatic_allowed is False
    assert dec.halt_reason == "routing_table_unavailable"
    assert dec.escalation_mode == "manual_escalation"
