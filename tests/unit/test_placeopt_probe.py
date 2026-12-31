"""PlaceOpt is an ECC executable dependency and has no MCP profile of its own."""

import json
import os
import subprocess
import sys

import pytest

from ecos_agent.runtime.discovery import discover
from ecos_agent.security.environment import child_environment


def binary(path, version):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!/bin/sh\n[ "$1" = --version ] || exit 1\necho "{version}"\n')
    path.chmod(0o700)
    return str(path)


def test_placeopt_discovery_precedence_and_child_settings(tmp_path, monkeypatch):
    explicit = binary(tmp_path / "custom", "custom")
    root = tmp_path / "managed"
    managed = binary(root / "bin/ecc-placeopt", "managed")
    fallback = binary(tmp_path / "tools/ecc-placeopt", "fallback")
    monkeypatch.setenv("PATH", str(tmp_path / "tools"))
    monkeypatch.setenv("ECC_PLACEOPT_BINARY", explicit)
    monkeypatch.setenv("CHIPCOMPILER_ECC_PLACEOPT_ROOT", str(root))
    assert discover("ecc-placeopt") == explicit
    for role in ("backend", "worker"):
        env = child_environment(role)
        assert env["ECC_PLACEOPT_BINARY"] == explicit
        assert env["CHIPCOMPILER_ECC_PLACEOPT_ROOT"] == str(root)
    for role in ("frontend", "rtl", "planner"):
        env = child_environment(role)
        assert "ECC_PLACEOPT_BINARY" not in env and "CHIPCOMPILER_ECC_PLACEOPT_ROOT" not in env
    (tmp_path / "custom").chmod(0o600)
    assert discover("ecc-placeopt") == managed
    monkeypatch.delenv("CHIPCOMPILER_ECC_PLACEOPT_ROOT")
    assert discover("ecc-placeopt") == fallback


def test_placeopt_ignores_untrusted_and_frozen_locations(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    bundle = tmp_path / "bundle"
    writable = tmp_path / "writable"
    for folder in (tmp_path, bundle, bundle / "bin", writable):
        binary(folder / "ecc-placeopt", "unsafe")
    writable.chmod(0o777)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    monkeypatch.setenv("PATH", os.pathsep.join(map(str, [".", tmp_path, bundle, writable])))
    monkeypatch.setenv("ECC_PLACEOPT_BINARY", "./ecc-placeopt")
    monkeypatch.setenv("CHIPCOMPILER_ECC_PLACEOPT_ROOT", str(bundle))
    assert discover("ecc-placeopt") is None
    assert "ECC_PLACEOPT_BINARY" not in child_environment()
    assert "CHIPCOMPILER_ECC_PLACEOPT_ROOT" not in child_environment()
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "ecc-placeopt").symlink_to(bundle / "ecc-placeopt")
    monkeypatch.setenv("PATH", str(tools))
    assert discover("ecc-placeopt") is None


@pytest.mark.parametrize("command", ["probe", "doctor"])
@pytest.mark.parametrize("installed", [True, False])
def test_placeopt_probe_is_independent_of_mcp_profiles(tmp_path, monkeypatch, command, installed):
    for key in (
        "ECOS_ECC_BIN",
        "ECC_PLACEOPT_BINARY",
        "CHIPCOMPILER_ECC_PLACEOPT_ROOT",
        "ECOS_FE_CLI",
        "ECOS_FE_COMPILER_ROOT",
        "CHIPCOMPILER_ECC_FE_ROOT",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    binary(tmp_path / "ecc", "ECC 1.0")
    if installed:
        binary(tmp_path / "ecc-placeopt", "PlaceOpt 2.0")
    argv = [sys.executable, "-I", "-m", "ecos_agent", command]
    raw = subprocess.check_output([*argv, "--json"])
    assert len(raw) < 16384
    data = json.loads(raw)
    assert data["backendAvailable"] and data["eccVersion"] == "ECC 1.0"
    assert data["placeoptAvailable"] is installed
    assert data["placeoptVersion"] == ("PlaceOpt 2.0" if installed else None)
    assert ("ecc-placeopt" in data["missingCapabilities"]) is not installed
    assert data["profiles"] == ["core"] and len(data["tools"]) == 31
    output = subprocess.check_output(argv, text=True)
    expected = "PlaceOpt available (PlaceOpt 2.0)" if installed else "PlaceOpt unavailable"
    assert expected in output
