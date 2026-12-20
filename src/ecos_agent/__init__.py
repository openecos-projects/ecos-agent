"""Headless ECC tools over MCP."""

from collections.abc import Sequence

from ecos_agent.contracts.loader import CONTRACT as CONTRACT
from ecos_agent.contracts.metadata import CONTRACT_VERSION as CONTRACT_VERSION
from ecos_agent.contracts.metadata import MCP_PROTOCOL_VERSIONS
from ecos_agent.contracts.metadata import SERVER_NAME as SERVER_NAME
from ecos_agent.contracts.metadata import __version__ as __version__

__all__ = ["MCP_PROTOCOL_VERSIONS", "run_mcp"]


def run_mcp(argv: Sequence[str] | None = None) -> int:
    from ecos_agent.cli.mcp import run_mcp as run

    return run(argv)
