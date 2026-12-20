"""Regression tests for budget-aware cloud capabilities compaction."""

from __future__ import annotations

import json

from ecos_agent.adapters.cloud.rest.runtime import compact_capabilities, compact_diagnostics
from ecos_agent.security.output_budget import BUSINESS_PAYLOAD_BUDGET_BYTES, OutputBudgeter


def test_compact_capabilities_preserves_discovery_fields_when_runtime_exceeds_budget() -> None:
    user = {"authMethod": "api_token", "tokenScopes": ["read", "candidate"]}
    raw_runtime = {
        "pdks": [
            {
                "id": "ics55",
                "pdkFamily": "v2",
                "track": "9T",
                "available": True,
                "verboseDoctor": "x" * 6000,
            }
        ],
        "mpcs": [
            {
                "id": "mpc:mpc-user-kit",
                "version": "1.0.0",
                "contractVersion": "mpc66_v1",
                "available": True,
                "spec": {"blob": "y" * 5200},
            }
        ],
        "runner": {"status": "ready"},
        "templates": [{"id": f"tpl_{i}", "summary": "z" * 400} for i in range(15)],
    }

    compacted = compact_capabilities(user, raw_runtime)
    encoded = OutputBudgeter().encode(compacted)
    assert len(encoded.encode("utf-8")) <= BUSINESS_PAYLOAD_BUDGET_BYTES
    decoded = json.loads(encoded)
    assert decoded.get("truncated") is not True
    assert decoded["user"] == user
    assert decoded["runtime"]["pdks"] == [
        {"id": "ics55", "pdkFamily": "v2", "track": "9T", "available": True}
    ]
    assert decoded["runtime"]["mpcs"] == [
        {
            "id": "mpc:mpc-user-kit",
            "version": "1.0.0",
            "contractVersion": "mpc66_v1",
            "available": True,
        }
    ]
    assert decoded["runtime"]["runner"] == {"status": "ready"}


def test_compact_diagnostics_drops_idle_steps_before_budget_truncation() -> None:
    payload = {
        "schemaVersion": 1,
        "project": {"projectId": "proj_1", "mpcContractVersion": "mpc66_v1"},
        "workspace": {"workspaceId": "ws_mpc66"},
        "mpc": {"passed": True, "contractVersion": "mpc66_v1", "summary": "ok"},
        "flow": {
            "completedSteps": 0,
            "totalSteps": 22,
            "activeJobs": [],
            "steps": [
                {
                    "stepId": f"step_{i}",
                    "name": f"step_{i}",
                    "tool": "ecc",
                    "state": "not-started",
                    "summary": "x" * 220,
                }
                for i in range(22)
            ],
        },
        "bounds": {"maxFindings": 32, "truncatedSections": []},
    }
    compacted = compact_diagnostics(payload)
    encoded = OutputBudgeter().encode(compacted)
    assert len(encoded.encode("utf-8")) <= BUSINESS_PAYLOAD_BUDGET_BYTES
    decoded = json.loads(encoded)
    assert decoded.get("truncated") is not True
    assert decoded["schemaVersion"] == 1
    assert decoded["project"]["mpcContractVersion"] == "mpc66_v1"
    assert decoded["mpc"]["passed"] is True
    assert decoded["flow"]["steps"] == []
    assert "flow.steps" in decoded["bounds"]["truncatedSections"]
