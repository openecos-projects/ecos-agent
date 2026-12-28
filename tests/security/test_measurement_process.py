"""Black-box exit codes and privacy at the ECC executable boundary."""

import json
import os
import sys

import pytest

from ecos_agent.bootstrap import _discover
from ecos_agent.cli.mcp import _parser


@pytest.mark.skipif(os.name != "posix", reason="POSIX executable fixture")
@pytest.mark.parametrize(
    "tool,schema,profile,status",
    [
        ("ecc_area_estimate", "ecc-area-measurement-v1", "fast-estimate-v1", "failed"),
        ("ecc_area_estimate", "ecc-area-measurement-v1", "fast-estimate-v1", "resource_limit"),
        ("ecc_timing_estimate", "ecc-timing-measurement-v1", "timing-opt-v1", "sta_failed"),
    ],
)
def test_real_exit_one_does_not_echo_child_streams(tmp_path, tool, schema, profile, status):
    payload = {
        "schemaVersion": schema,
        "profileId": profile,
        "status": status,
        "warnings": ["check mapping", "stderr: SENSITIVE", "sk-SENSITIVE"],
        "stdout": "SENSITIVE",
        "stack": "Traceback SENSITIVE",
        "resourceUsage": {"elapsedSec": 5, "apiKey": "SENSITIVE"},
        "routing": {"automatic_allowed": True},
        "postSynthSta": None,
        "criticalPaths": [],
    }
    cli = tmp_path / "ecc-test"
    cli.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        f"assert sys.argv[sys.argv.index('--profile') + 1] == {profile!r}\n"
        f"print({json.dumps(payload)!r})\n"
        "print('Traceback: accessToken=SENSITIVE', file=sys.stderr)\n"
        "sys.exit(1)\n"
    )
    cli.chmod(0o700)
    args = _parser().parse_args(
        [
            "--project",
            str(tmp_path),
            "--policy",
            "candidate",
            "--ecc-bin",
            str(cli),
            "--max-output-bytes",
            "1024",
        ]
    )
    registry = _discover(args)[1]
    response = registry.call(tool, {"profile": profile} if tool == "ecc_timing_estimate" else {})
    text = response["content"][0]["text"]
    assert response["isError"] and "SENSITIVE" not in text
    result = json.loads(text)
    assert result["status"] == status
    assert result["ecos_error"]["code"] == "operation.compilation_failed"
    assert result["routing"]["automatic_allowed"] is False
    assert result["resourceUsage"] == {"elapsedSec": 5}
    assert result["warnings"] == ["check mapping"]
