"""Check selected ECC-FE capabilities through its CLI without importing the engine."""

import os

import pytest

from ecos_agent.adapters.ecc_frontend.capabilities import operations
from ecos_agent.runtime.discovery import discover


def test_frontend_discovery(monkeypatch):
    binary = os.getenv("ECOS_TEST_FE_CLI")
    if not binary:
        pytest.skip("Set ECOS_TEST_FE_CLI to the frontend CLI")
    monkeypatch.setenv("ECOS_FE_CLI", binary)
    assert {"check", "status", "report.qor", "handoff", "run"} <= set(
        operations(discover("ecc-fe"))
    )
