"""Advertise MCP capabilities and enforce tool policy at the dispatch boundary."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from ecos_agent.contracts.catalog import ToolSpec
from ecos_agent.contracts.validation import ValidationError, validate_object
from ecos_agent.policy import OutputBudgeter, PolicyTier

from .protocol import RpcError

Arguments = dict[str, Any]
ToolHandler = Callable[[Arguments], object]


@dataclass(frozen=True)
class ResourceSpec:
    uri: str
    name: str
    text: str
    mime_type: str = "text/markdown"


@dataclass(frozen=True)
class PromptSpec:
    name: str
    description: str
    text: str


class ToolError(ValueError):
    """A failed tool operation whose message is suitable for the MCP client."""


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
        spec, handler = self.tools[name]
        try:
            validate_object("", args, spec.input_schema)
        except ValidationError as exc:
            raise RpcError(-32602, str(exc)) from exc
        try:
            required = spec.policy_for(args)
            if self.policy < required:
                policy_name = required.name.lower().replace("_", "-")
                raise ToolError(f"{name} requires the {policy_name} policy")
            result = handler(args)
        except (ToolError, OSError, ValueError) as exc:
            return self._content({"error": str(exc)}, is_error=True)
        return self._content(result)

    def _content(self, value: object, *, is_error: bool = False) -> dict[str, object]:
        return {
            "content": [{"type": "text", "text": self.budget.encode(value)}],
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
