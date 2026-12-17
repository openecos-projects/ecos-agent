"""Load the packaged contract without relying on a source checkout."""

import json
from dataclasses import dataclass
from hashlib import sha256
from importlib.resources import files
from typing import Any

from ecos_agent.core.models import PolicyTier, parse_policy

FILENAME = "mcp_contract.v1.json"
RAW = files("ecos_agent.contracts").joinpath(FILENAME).read_bytes()
DIGEST = sha256(RAW).hexdigest()
CONTRACT = json.loads(RAW)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]
    required_policy: PolicyTier
    actions: dict[str, PolicyTier]

    @classmethod
    def load(cls, row: dict[str, Any]) -> "ToolSpec":
        return cls(
            row["name"],
            row["description"],
            row["inputSchema"],
            parse_policy(row["minimumPolicy"]),
            {k: parse_policy(v) for k, v in row["actionPolicies"].items()},
        )

    def policy_for(self, args: dict[str, Any]) -> PolicyTier:
        return self.actions.get(args.get("action", ""), self.required_policy)

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
        }
