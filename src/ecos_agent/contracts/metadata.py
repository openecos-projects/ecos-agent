"""Shared MCP and release identity for discovery, sessions and the public API."""

from ecos_agent.contracts.loader import CONTRACT

SERVER_NAME = CONTRACT["serverName"]
CONTRACT_VERSION = CONTRACT["contractVersion"]
__version__ = "0.2.0-alpha.2.post2"
MCP_PROTOCOL_VERSIONS = ("2025-03-26", "2025-06-18", "2024-11-05")
