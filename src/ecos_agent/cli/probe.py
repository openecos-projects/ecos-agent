"""Compact discovery for Studio and command-line diagnostics."""

import subprocess

from ecos_agent.adapters.ecc_frontend.capabilities import operations
from ecos_agent.contracts.catalog import profile
from ecos_agent.contracts.loader import DIGEST
from ecos_agent.contracts.metadata import (
    CONTRACT_VERSION,
    MCP_PROTOCOL_VERSIONS,
    SERVER_NAME,
    __version__,
)
from ecos_agent.core.capabilities import profiles
from ecos_agent.runtime.discovery import discover, discover_optional_tools, resolve_ecc_bin
from ecos_agent.runtime.process import run_bounded
from ecos_agent.security.output_budget import json_text
from ecos_agent.security.redaction import redact


def version(binary: str | None, role: str) -> str | None:
    if not binary:
        return None
    try:
        result = run_bounded([binary, "--version"], timeout=3, role=role, limit=512)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode or not result.stdout.strip():
        return None
    return redact(result.stdout.strip().splitlines()[0][:120])


def probe(binary: str | None, as_json: bool) -> None:
    command = resolve_ecc_bin(binary)
    placeopt = discover("ecc-placeopt")
    optional = discover_optional_tools()
    enabled = profiles(optional)
    executables = {"ecc": command, "ecc-placeopt": placeopt, **optional}
    missing = [name for name, path in executables.items() if not path]
    data = dict(
        schemaVersion=1,
        agentVersion=__version__,
        serverName=SERVER_NAME,
        contractVersion=CONTRACT_VERSION,
        contractMajor=int(CONTRACT_VERSION.split(".")[0]),
        contractDigest=DIGEST,
        protocolVersions=MCP_PROTOCOL_VERSIONS,
        profiles=enabled,
        tools=[s.name for group in enabled for s in profile(group)],
        backendAvailable=bool(command),
        placeoptAvailable=bool(placeopt),
        frontendAvailable=bool(optional["ecc_fe"]),
        frontendOperations=operations(optional["ecc_fe"]),
        cloudProxyAvailable=True,
        missingCapabilities=missing,
        eccVersion=version(command[0] if command else None, "backend"),
        placeoptVersion=version(placeopt, "backend"),
        eccFeVersion=version(optional["ecc_fe"], "frontend"),
    )
    text = json_text(data)
    if len(text.encode()) + 1 >= 16384:
        raise ValueError("Probe exceeds Studio limit")
    if as_json:
        print(text)
    else:
        print(f"ecos-agent {__version__}   {SERVER_NAME} contract {CONTRACT_VERSION}   {DIGEST}")
        print("Enabled profiles", ", ".join(enabled))
        status = "available" if placeopt else "unavailable"
        if data["placeoptVersion"]:
            status += f" ({data['placeoptVersion']})"
        print("PlaceOpt", status)
        print("Unavailable executables", ", ".join(missing) or "none")
        print("Cloud proxy available. Cloud credentials were not tested.")
