import hashlib
import json
import subprocess
from pathlib import Path

import jsonschema
import pytest

from ecos_agent.bootstrap import _discover
from ecos_agent.cli.mcp import _parser
from ecos_agent.contracts.catalog import TOOLS
from ecos_agent.contracts.exporter import check
from ecos_agent.contracts.loader import CONTRACT, RAW
from ecos_agent.core.atomic import write_bytes_atomic
from ecos_agent.protocol.jsonrpc import RpcError
from ecos_agent.security.output_budget import OutputBudgeter
from ecos_agent.sessions.provider import ownership


def load(name):
    return json.loads(Path("contracts", name + ".json").read_bytes())


def test_publication():
    jsonschema.validate(CONTRACT, load("mcp_contract.schema"))
    assert RAW == Path("contracts/mcp_contract.v1.json").read_bytes()
    assert subprocess.check_output(["ecos-agent", "contract", "export"]) == RAW
    assert check() == hashlib.sha256(RAW).hexdigest()
    assert CONTRACT["contractVersion"] == "1.3.0"
    assert len(CONTRACT["canonicalTools"]) == CONTRACT["canonicalCount"] == 31
    assert len(CONTRACT["optionalTools"]) == 2
    for tool in CONTRACT["canonicalTools"] + CONTRACT["optionalTools"]:
        spec = TOOLS[tool["name"]]
        assert spec.describe() == {k: tool[k] for k in ("name", "description", "inputSchema")}
        assert spec.required_policy.name.lower().replace("_", "-") == tool["minimumPolicy"]
        assert {k: v.name.lower().replace("_", "-") for k, v in spec.actions.items()} == tool[
            "actionPolicies"
        ]


def test_distribution_drift(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("contracts").mkdir()
    write_bytes_atomic(Path("contracts/mcp_contract.v1.json"), RAW + b" ")
    with pytest.raises(ValueError, match="differs"):
        check()


def test_golden_examples():
    for group in ("invalid", "denials"):
        for row in load("fixtures/" + group):
            _, registry = _discover(
                _parser().parse_args(["--policy", row.get("policy", "read-only")])
            )
            if "code" in row:
                with pytest.raises(RpcError) as exc:
                    registry.call(row["name"], row["arguments"])
                assert exc.value.code == row["code"]
            else:
                result = registry.call(row["name"], row["arguments"])
                assert result["isError"] and row["required"] in result["content"][0]["text"]
    row = load("fixtures/truncation")
    budget = OutputBudgeter(row["maxBytes"])
    output = budget.encode(row["value"])
    assert budget.fits_wire_budget(output)
    assert json.loads(output)["original_bytes"] == row["originalBytes"]
    assert json.loads(output)["truncated"] == row["truncated"]


def test_versioned_schemas():
    data = subprocess.check_output(["ecos-agent", "probe", "--json"])
    assert len(data) < 16384
    probe = json.loads(data)
    jsonschema.validate(probe, load("probe.v1.schema"))
    assert probe["contractDigest"] == hashlib.sha256(RAW).hexdigest()
    assert probe["contractVersion"] == CONTRACT["contractVersion"]
    assert probe["tools"][:31] == CONTRACT["profiles"]["core"]
    jsonschema.validate(
        dict(**ownership(), sessionId="s", workspaceId="w", status="running"),
        load("session.v1.schema"),
    )
