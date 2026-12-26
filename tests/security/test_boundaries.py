import io
import json
import subprocess
import sys
import time
from unittest.mock import Mock

import pytest

from ecos_agent.adapters.cloud.mcp_bridge import HttpMcpBridge
from ecos_agent.adapters.ecc_backend.client import EccSubprocessRunner
from ecos_agent.adapters.rtl.files import file_patch, file_read
from ecos_agent.bootstrap import _discover
from ecos_agent.cli.mcp import _parser
from ecos_agent.core.errors import ToolError
from ecos_agent.core.models import PolicyTier
from ecos_agent.protocol.stdio import MAX_BATCH, MAX_FRAME, MAX_HEADER, serve
from ecos_agent.runtime.discovery import discover, resolve_ecc_bin
from ecos_agent.runtime.filesystem import read_bytes
from ecos_agent.runtime.launch import agent_command
from ecos_agent.runtime.process import run_bounded
from ecos_agent.security.path_guard import PathGuard, write_atomic
from ecos_agent.security.redaction import redact
from ecos_agent.sessions.provider import ownership
from ecos_agent.sessions.standalone.store import Store


def test_policy_ceiling_prevents_execution(tmp_path, monkeypatch):
    monkeypatch.setenv("ECOS_AGENT_MAX_POLICY", "read-only")
    _, registry = _discover(
        _parser().parse_args(["--project", str(tmp_path), "--policy", "workspace-write"])
    )
    result = registry.call("ecc_file_patch", {"path": "example.v", "content": "unsafe"})
    assert result["isError"] and "workspace-write" in result["content"][0]["text"]
    assert not list(tmp_path.iterdir())


def test_no_follow_even_after_validation(tmp_path):
    root = tmp_path / "root"
    (root / "rtl").mkdir(parents=True)
    (tmp_path / "source.v").write_text("outside")
    guard = PathGuard(root)
    validated = guard.resolve_unlinked("rtl/source.v")
    validated.parent.rmdir()
    validated.parent.symlink_to(tmp_path)
    with pytest.raises(OSError):
        read_bytes(validated)
    for name in ("../source.v", "rtl/source.v"):
        with pytest.raises(ValueError):
            file_read(guard, {"path": name})
        with pytest.raises(ValueError):
            file_patch(guard, {"path": name, "content": "edit"})
    assert (tmp_path / "source.v").read_text() == "outside"


def test_subprocess_secrets_and_library_path(monkeypatch, tmp_path):
    for key in ("OPENAI_API_KEY", "ECC_API_TOKEN", "PYTHONPATH", "ANTHROPIC_API_KEY", "CUSTOM_PAT"):
        monkeypatch.setenv(key, "confidential-value")
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", str(tmp_path))
    monkeypatch.setenv("LD_LIBRARY_PATH", "bad")
    result = EccSubprocessRunner([sys.executable], tmp_path).run(
        "-c", "import json,os;print(json.dumps(dict(os.environ)))"
    )
    assert "confidential-value" not in result.values()
    assert result["LD_LIBRARY_PATH"] == str(tmp_path)
    value = redact(
        {
            "message": "Bearer hidden-value ECC_API_TOKEN=another-value confidential-value",
            "password": "password-value",
        }
    )
    assert "-value" not in json.dumps(value)


def test_bounded_pipes_and_escalation():
    result = run_bounded(
        [
            sys.executable,
            "-c",
            "import sys; print('x'*2000000); print('y'*2000000,file=sys.stderr)",
        ],
        limit=1024,
        timeout=10,
    )
    for stream in (result.stdout, result.stderr):
        assert stream.endswith("[truncated]") and len(stream) < 1100
    start = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        run_bounded(
            [
                sys.executable,
                "-c",
                "import time,signal; signal.signal(signal.SIGTERM,signal.SIG_IGN); time.sleep(60)",
            ],
            timeout=0.4,
        )
    assert time.monotonic() - start < 5


def test_frozen_discovery_never_recurses(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.delenv("ECOS_ECC_BIN", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    (tmp_path / "ecc").symlink_to(sys.executable)
    assert resolve_ecc_bin() == ()
    with pytest.raises(ToolError, match="unavailable"):
        EccSubprocessRunner([], tmp_path).run("config")
    assert agent_command() == [sys.executable]


def test_managed_discovery(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    for name in ("ecc", "managed", "explicit", "slang", "ecc-fe"):
        p = tmp_path / name
        p.write_text("#!/bin/sh\nexit 0\n")
        p.chmod(0o700)
    managed = str(tmp_path / "managed")
    for key in ("ECOS_ECC_BIN", "ECOS_FE_CLI", "ECOS_SLANG"):
        monkeypatch.setenv(key, managed)
    assert resolve_ecc_bin() == (managed,)
    assert resolve_ecc_bin("explicit") == (str(tmp_path / "explicit"),)
    assert discover("slang") == discover("ecc-fe") == managed


@pytest.mark.parametrize("entry", ["ecos-agent", "ecos-agent.pyz", "__main__.py", "ecc-mcp"])
def test_worker_format(monkeypatch, tmp_path, entry):
    monkeypatch.delenv("ECOS_AGENT_BIN", raising=False)
    path = tmp_path / entry
    monkeypatch.setattr(sys, "argv", [str(path)])
    expected = {"ecos-agent": [str(path)], "ecos-agent.pyz": [sys.executable, "-I", str(path)]}
    assert agent_command() == expected.get(entry, [sys.executable, "-I", "-m", "ecos_agent"])


def test_session_owner_pinned(tmp_path):
    store = Store(tmp_path)
    session = "123456abcdef"
    data = dict(**ownership(), sessionId=session, rounds=[])
    with store.locked(create=True):
        store.save(data)
        assert store.load(session) == data
        data["provider"] = "studio"
        write_atomic(store.guard, store.path(session), json.dumps(data))
        with pytest.raises(ToolError, match="provider"):
            store.load(session)


def test_http_bridge_no_replay():
    client = Mock()
    bridge = HttpMcpBridge(client, PolicyTier.READ_ONLY)
    with pytest.raises(ToolError):
        bridge.call("ecc_sim_run", {})
    client.request.assert_not_called()
    client.request.return_value = {"jsonrpc": "2.0", "id": "wrong", "result": {}}
    with pytest.raises(ToolError):
        bridge.call("ecc_capabilities", {})
    client.request.assert_called_once()


@pytest.mark.parametrize(
    "data",
    [
        b"Content-Length: 1\r\nContent-Length: 1\r\n\r\n",
        b"Content-Length: 1\r\nX: " + b"a" * MAX_HEADER + b"\r\n\r\n",
        f"Content-Length: {MAX_FRAME + 1}\r\n\r\n".encode(),
        b"x" * (MAX_FRAME + 1),
        b"[" * 70 + b"]" * 70,
        json.dumps([{}] * (MAX_BATCH + 1)).encode(),
        json.dumps(dict(jsonrpc="2.0", method="ping", id="x" * 1025)).encode(),
    ],
)
def test_frame_limits(data):
    output = io.BytesIO()
    dispatch = Mock()
    serve(io.BytesIO(data), output, dispatch)
    assert b'"error"' in output.getvalue()
    dispatch.assert_not_called()


def test_f15_output_budget_sanitizes_numeric_facts_on_fast_and_compact_paths():
    from ecos_agent.security.output_budget import OutputBudgeter

    budgeter = OutputBudgeter(16384)
    sample_facts = {
        "safe_pos": 9007199254740991,
        "safe_neg": -9007199254740991,
        "unsafe_pos": 9007199254740992,
        "unsafe_neg": -9007199254740992,
        "frac": 1.5,
        "flag": True,
    }
    fast_out = json.loads(
        budgeter.encode(
            {
                "repair_card": {"action_id": "act_fast", "numeric_facts_bp": sample_facts},
                "action": {
                    "action_id": "act_fast_2",
                    "numeric_facts_bp": {"unsafe": 9007199254740992, "ok": 42},
                },
            }
        )
    )
    assert fast_out["repair_card"]["numeric_facts_bp"] == {
        "safe_pos": 9007199254740991,
        "safe_neg": -9007199254740991,
    }
    assert fast_out["action"]["numeric_facts_bp"] == {"ok": 42}

    compact_out = json.loads(
        budgeter.encode(
            {
                "repair_card": {"action_id": "act_compact", "numeric_facts_bp": sample_facts},
                "bulk": "x" * 6000,
            }
        )
    )
    assert compact_out["repair_card"]["numeric_facts_bp"] == {
        "safe_pos": 9007199254740991,
        "safe_neg": -9007199254740991,
    }

    # R10-12: Non-JSON floats (1e400 / inf) and huge ints (10**5000) never raise during raw check
    non_json_out = json.loads(
        budgeter.encode(
            {"repair_card": {"numeric_facts_bp": {"x": float("inf"), "huge": 10**5000, "valid": 3}}}
        )
    )
    assert non_json_out["repair_card"]["numeric_facts_bp"] == {"valid": 3}

    # R10-12: Valid-JSON oversized card reports exact raw original_bytes & retains valid facts
    oversized_valid = {
        "repair_card": {
            "action_id": "act_big",
            "numeric_facts_bp": {f"fact_{i:02d}_{'k' * 24}": i + 1 for i in range(16)},
        }
    }
    raw_len = len(
        json.dumps(oversized_valid, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    assert raw_len > 512
    enc_big = json.loads(budgeter.encode(oversized_valid))
    assert enc_big["truncated"] is True
    assert enc_big["original_bytes"] == raw_len
    assert len(enc_big["repair_card"]["numeric_facts_bp"]) > 0

    mixed_invalid = {
        "repair_card": {
            "action_id": "act_mixed",
            "numeric_facts_bp": {
                **{f"bad_{i:02d}": "x" * 40 for i in range(18)},
                "valid_keep": 7,
            },
        }
    }
    enc_mixed = json.loads(budgeter.encode(mixed_invalid))
    assert enc_mixed["truncated"] is True
    assert enc_mixed["original_bytes"] == len(
        json.dumps(mixed_invalid, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    assert enc_mixed["repair_card"]["numeric_facts_bp"] == {"valid_keep": 7}

    # R11-09: 8 x 64-byte keys + small valid key 'z':2 retains 7 large + 'z' (8 facts, <= 512 B)
    eight_plus_small = {
        "repair_card": {
            "numeric_facts_bp": {
                **{f"k{i}_{'a' * 61}": 1 for i in range(8)},
                "z": 2,
            }
        }
    }
    enc_8p = json.loads(budgeter.encode(eight_plus_small))
    assert enc_8p["truncated"] is True
    assert len(enc_8p["repair_card"]["numeric_facts_bp"]) == 8
    assert enc_8p["repair_card"]["numeric_facts_bp"]["z"] == 2
    assert len(json.dumps(enc_8p["repair_card"], separators=(",", ":")).encode("utf-8")) <= 512

    # R11-09: Malformed non-JSON remediation fields (10**5000, inf) never throw
    assert json.loads(budgeter.encode({"action": {"tier": 10**5000}})) == {"action": {}}
    assert json.loads(budgeter.encode({"action": {"tier": float("inf")}})) == {"action": {}}

    # R12-06: Lone UTF-16 surrogates, "__proto__" key, and nested non-finite parity with Web
    assert json.loads(budgeter.encode({"action": {"numeric_facts_bp": {"\ud800": 1, "z": 2}}})) == {
        "action": {"numeric_facts_bp": {"z": 2}}
    }
    surrogate_compact = json.loads(
        budgeter.encode({"action": {"label": "\ud800"}, "padding": "x" * 6000})
    )
    assert surrogate_compact["truncated"] is True
    assert surrogate_compact["action"] == {}
    assert (
        budgeter.encode({"action": {"numeric_facts_bp": {"__proto__": 1, "z": 2}}})
        == '{"action":{"numeric_facts_bp":{"__proto__":1,"z":2}}}'
    )
    assert json.loads(budgeter.encode({"action": {"tier": {"n": float("inf")}}})) == {"action": {}}
    nested_inf_compact = json.loads(
        budgeter.encode({"action": {"tier": {"n": float("inf")}}, "padding": "x" * 6000})
    )
    assert nested_inf_compact["truncated"] is True
    assert nested_inf_compact["action"] == {}

    # R13-10: Malformed surrogate dictionary keys MUST be dropped BEFORE normalization (never
    # renamed to collide with or overwrite validated remediation cards regardless of key order).
    assert json.loads(
        budgeter.encode(
            {
                "action": {"target_bp": 7},
                "a\ud800ction": {"target_bp": 9007199254740992},
            }
        )
    ) == {"action": {"target_bp": 7}}
    assert json.loads(
        budgeter.encode(
            {
                "a\ud800ction": {"target_bp": 9007199254740992},
                "action": {"target_bp": 7},
            }
        )
    ) == {"action": {"target_bp": 7}}
    assert json.loads(budgeter.encode({"a\ud800ction": {"target_bp": 9007199254740992}})) == {}
    cyc: dict[str, object] = {}
    cyc["self"] = cyc
    assert json.loads(budgeter.encode({"action": {"target_bp": 7, "loop": cyc}})) == {
        "action": {"target_bp": 7}
    }
    # R14-F10: Cyclic root payload with malformed surrogate key never raises Circular reference
    root_cyc: dict[str, object] = {
        "action": {"target_bp": 7},
        "a\ud800ction": {"target_bp": 999},
    }
    root_cyc["self"] = root_cyc
    assert json.loads(budgeter.encode(root_cyc)) == {"action": {"target_bp": 7}}
    # R15-07: Tuple-mediated cyclic payloads (outer and inside remediation cards) never raise
    tuple_root_cyc: dict[str, object] = {"action": {"target_bp": 7}}
    tuple_root_cyc["nested"] = (tuple_root_cyc,)
    assert json.loads(budgeter.encode(tuple_root_cyc)) == {
        "action": {"target_bp": 7},
        "nested": [],
    }
    card_tuple_cyc: dict[str, object] = {"action": {"target_bp": 7, "loop": (cyc,)}}
    assert json.loads(budgeter.encode(card_tuple_cyc)) == {"action": {"target_bp": 7}}
    # Shared non-cyclic tuples remain preserved
    shared_tup = (1, 2)
    assert json.loads(budgeter.encode({"a": shared_tup, "b": shared_tup})) == {
        "a": [1, 2],
        "b": [1, 2],
    }
