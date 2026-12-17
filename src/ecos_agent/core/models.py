from dataclasses import dataclass
from enum import IntEnum
from typing import Any

Arguments = dict[str, Any]


class PolicyTier(IntEnum):
    READ_ONLY = 0
    CANDIDATE = 1
    WORKSPACE_WRITE = 2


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


def parse_policy(raw: str) -> PolicyTier:
    try:
        return PolicyTier[raw.upper().replace("-", "_")]
    except KeyError:
        raise ValueError(f"Unknown policy: {raw}") from None
