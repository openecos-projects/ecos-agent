"""Advertise MCP capabilities and enforce tool policy at the dispatch boundary."""

from collections.abc import Callable, Iterable
from typing import NamedTuple

from ecos_agent.contracts.catalog import ToolSpec
from ecos_agent.contracts.validation import validate_object
from ecos_agent.core.errors import StructuredToolError, ToolError, ValidationError
from ecos_agent.core.models import Arguments, PolicyTier, PromptSpec, ResourceSpec
from ecos_agent.protocol.jsonrpc import RpcError
from ecos_agent.security.output_budget import OutputBudgeter, json_text, wire_request_id
from ecos_agent.security.policy import authorize
from ecos_agent.security.redaction import redact

ToolHandler = Callable[[Arguments], object]


class ToolBinding(NamedTuple):
    spec: ToolSpec
    handler: ToolHandler


class Registry:
    def __init__(
        self,
        tools: Iterable[tuple[ToolSpec, ToolHandler]],
        resources: Iterable[ResourceSpec],
        prompts: Iterable[PromptSpec],
        policy: PolicyTier,
        budget: OutputBudgeter,
    ):
        self.tools = {spec.name: (spec, handler) for spec, handler in tools}
        self.resources = {spec.uri: spec for spec in resources}
        self.prompts = {spec.name: spec for spec in prompts}
        self.policy = policy
        self.budget = budget

    def call(self, name: str, args: Arguments) -> dict[str, object]:
        if name not in self.tools:
            raise RpcError(-32602, "Unknown tool")
        if len(json_text(wire_request_id.get()).encode()) > self.budget.max_bytes - 384:
            raise RpcError(-32600, "Request ID exceeds tool budget")
        spec, handler = self.tools[name]
        try:
            validate_object("", args, spec.input_schema)
        except ValidationError as exc:
            raise RpcError(-32602, str(exc)) from exc
        try:
            authorize(spec.name, spec.policy_for(args), self.policy)
            result = handler(args)
        except StructuredToolError as exc:
            try:
                return self._content(exc.payload, is_error=True)
            except (ValueError, RecursionError):
                return self._content(
                    {"error": "Invalid or oversized error envelope"}, is_error=True
                )
        except (ToolError, OSError, ValueError) as exc:
            return self._content({"error": str(exc)}, is_error=True)
        return self._content(result)

    def _content(self, value: object, *, is_error: bool = False) -> dict[str, object]:
        return {
            "content": [{"type": "text", "text": self.budget.encode(redact(value))}],
            "isError": is_error,
        }

    def read(self, uri: str) -> dict[str, object]:
        if uri not in self.resources:
            raise RpcError(-32602, "Unknown resource")
        spec = self.resources[uri]
        encoded = self.budget.encode(spec.text)
        if encoded.startswith('"'):
            return {"contents": [{"uri": uri, "mimeType": spec.mime_type, "text": spec.text}]}
        return {"contents": [{"uri": uri, "mimeType": "application/json", "text": encoded}]}
