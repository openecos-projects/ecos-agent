"""Exercise real release formats from outside the checkout."""

import hashlib
import json
import os
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from ecos_agent.core import toml as tomllib

ROOT = Path(__file__).parents[2]
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
RAW = (ROOT / "contracts/mcp_contract.v1.json").read_bytes()


def run(*cmd, cwd=ROOT, stdin=b""):
    return subprocess.check_output(
        cmd,
        input=stdin,
        cwd=cwd,
        timeout=180,
        env={
            k: v
            for k, v in os.environ.items()
            if k not in {"PYTHONPATH", "ECOS_ECC_BIN", "ECOS_FE_CLI", "ECOS_AGENT_BIN"}
        },
    )


def smoke(tmp_path, *cmd):
    assert run(*cmd, "--version", cwd=tmp_path).decode().strip() == VERSION
    report = run(*cmd, "probe", "--json", cwd=tmp_path)
    assert len(report) < 16384 and json.loads(report)["schemaVersion"] == 1
    assert (
        run(*cmd, "contract", "check", cwd=tmp_path).decode().strip()
        == hashlib.sha256(RAW).hexdigest()
    )
    data = b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26"}}\n{"jsonrpc":"2.0","id":2,"method":"resources/list"}\n'
    init, books = map(json.loads, run(*cmd, "mcp", cwd=tmp_path, stdin=data).splitlines())
    assert init["result"]["serverInfo"] == dict(name="ecc-mcp", version=VERSION)
    assert len(books["result"]["resources"]) == 9


def test_wheel_and_sdist(tmp_path):
    run("uv", "build", "--out-dir", tmp_path)
    (wheel,) = tmp_path.glob("*.whl")
    (archive,) = tmp_path.glob("*.tar.gz")
    with tarfile.open(archive) as bundle:
        assert any(
            n.endswith("ecos_agent/contracts/mcp_contract.v1.json") for n in bundle.getnames()
        )
    with zipfile.ZipFile(wheel) as package:
        assert package.read("ecos_agent/contracts/mcp_contract.v1.json") == RAW
        assert not any(
            b"Requires-Dist:" in package.read(p)
            for p in package.namelist()
            if p.endswith("/METADATA")
        )
    venv = tmp_path / "clean"
    run(sys.executable, "-m", "venv", "--without-pip", venv)
    binary = venv / ("Scripts" if os.name == "nt" else "bin")
    run("uv", "pip", "install", "--no-deps", "--offline", "--python", binary / "python", wheel)
    smoke(tmp_path, binary / "ecos-agent")
    assert len(json.loads(run(binary / "ecc-mcp", "--probe-tools", cwd=tmp_path))["tools"]) >= 31
    assert not (binary / "ecos-mcp").exists()


def test_zipapp(tmp_path):
    path = tmp_path / "agent.pyz"
    run(sys.executable, "scripts/build_zipapp.py", "--output", path)
    original = path.read_bytes()
    run(sys.executable, "scripts/build_zipapp.py", "--output", path)
    assert original == path.read_bytes()
    smoke(tmp_path, sys.executable, "-I", path)


def test_contract_bundle(tmp_path):
    run(sys.executable, "scripts/build_release.py", "--dist", tmp_path)
    (bundle,) = tmp_path.glob("*.tar.gz")
    first = bundle.read_bytes()
    run(sys.executable, "scripts/build_release.py", "--dist", tmp_path)
    assert first == bundle.read_bytes()
    for line in (tmp_path / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split("  ")
        assert hashlib.sha256((tmp_path / name).read_bytes()).hexdigest() == digest
    with tarfile.open(bundle) as archive:
        assert archive.extractfile("mcp_contract.v1.json").read() == RAW
        manifest = json.load(archive.extractfile("manifest.json"))
        assert manifest["contractDigest"] == hashlib.sha256(RAW).hexdigest()
        for name, digest in manifest["files"].items():
            assert hashlib.sha256(archive.extractfile(name).read()).hexdigest() == digest
        for item in json.loads(RAW)["playbooks"]:
            assert manifest["files"]["playbooks/" + item["filename"]] == item["sha256"]


@pytest.mark.skipif(sys.platform != "linux", reason="Linux release target")
def test_onedir(tmp_path):
    run(
        sys.executable,
        "-m",
        "PyInstaller",
        "--distpath",
        tmp_path,
        "--workpath",
        tmp_path / "work",
        "packaging/ecos-agent.spec",
    )
    smoke(tmp_path, tmp_path / "ecos-agent/ecos-agent")
