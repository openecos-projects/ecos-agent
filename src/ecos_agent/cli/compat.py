"""Run the v1 MCP parser directly."""

from ecos_agent.cli.mcp import run_mcp


def ecc_mcp_main() -> int:
    return run_mcp()
