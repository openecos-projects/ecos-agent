"""One JSON exchange over HTTP MCP. No fallback or automatic write replay."""

from uuid import uuid4

from ecos_agent.contracts.catalog import CANONICAL_TOOLS
from ecos_agent.contracts.validation import validate_object
from ecos_agent.core.errors import ToolError
from ecos_agent.core.models import Arguments, PolicyTier

from .client import CloudClient


class HttpMcpBridge:
    def __init__(self, client: CloudClient, policy: PolicyTier):
        self.client = client
        self.policy = policy
        self.allowed = {spec.name: spec for spec in CANONICAL_TOOLS}

    def call(self, name: str, args: Arguments) -> object:
        spec = self.allowed.get(name)
        if not spec:
            raise ToolError("Unknown cloud tool")
        validate_object("", args, spec.input_schema)
        if self.policy < spec.policy_for(args):
            raise ToolError("Cloud tool denied by policy")
        request_id = uuid4().hex
        reply = self.client.request(
            "POST",
            "/api/mcp",
            body={
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "tools/call",
                "params": {"name": name, "arguments": args},
            },
        )
        if (
            not isinstance(reply, dict)
            or reply.get("jsonrpc") != "2.0"
            or reply.get("id") != request_id
            or "result" not in reply
            or "error" in reply
        ):
            raise ToolError("Invalid or failed HTTP MCP response")
        return reply["result"]
