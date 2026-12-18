"""Headless ECC tools over MCP."""

from collections.abc import Sequence

from ecos_agent.contracts.loader import CONTRACT

SERVER_NAME = CONTRACT["serverName"]
CONTRACT_VERSION = CONTRACT["contractVersion"]


__all__ = ["MCP_PROTOCOL_VERSIONS", "run_mcp"]

__version__ = "0.1.0"
MCP_PROTOCOL_VERSIONS = ("2025-03-26", "2025-06-18", "2024-11-05")


def run_mcp(argv: Sequence[str] | None = None) -> int:
    from ecos_agent.cli.mcp import run_mcp as run

    return run(argv)
