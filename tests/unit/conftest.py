"""Shared ECC measurement boundary double."""

import sys
from unittest.mock import Mock

import pytest

from ecos_agent.bootstrap import _discover
from ecos_agent.cli.mcp import _parser


@pytest.fixture
def backend(tmp_path, monkeypatch):
    run = Mock()
    monkeypatch.setattr("ecos_agent.adapters.ecc_backend.client.run_bounded", run)

    def registry(policy="candidate", limit=16384):
        args = _parser().parse_args(
            [
                "--project",
                str(tmp_path),
                "--policy",
                policy,
                "--ecc-bin",
                sys.executable,
                "--max-output-bytes",
                str(limit),
            ]
        )
        return _discover(args)[1]

    return registry, run


@pytest.fixture
def crash_envelope():
    return {
        "schema_version": 1,
        "occurrence_id": "err_abcdefgh",
        "code": "tool.segfault",
        "category": "tool_crash",
        "message": "x" * 1024,
        "retryable": False,
        "retry_mode": "never",
    }
