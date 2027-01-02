"""Persist owner identity before creating the first candidate."""

from typing import TypedDict
from uuid import uuid4

from ecos_agent.contracts.metadata import CONTRACT_VERSION, __version__
from ecos_agent.core.errors import ToolError
from ecos_agent.core.models import Arguments

STANDALONE = "standalone"


class SessionReceipt(TypedDict):
    schemaVersion: int
    provider: str
    providerVersion: str
    contractVersion: str
    idempotencyKey: str


def ownership() -> SessionReceipt:
    return SessionReceipt(
        schemaVersion=1,
        provider=STANDALONE,
        providerVersion=__version__,
        contractVersion=CONTRACT_VERSION,
        idempotencyKey=uuid4().hex,
    )


def require_owner(state: Arguments, provider: str) -> None:
    if state.get("provider") != provider:
        raise ToolError("Session belongs to a different or unknown provider")
    contract_version = state.get("contractVersion")
    if (
        state.get("schemaVersion") != 1
        or not isinstance(contract_version, str)
        or contract_version.split(".")[0] != CONTRACT_VERSION.split(".")[0]
        or not state.get("idempotencyKey")
        or not state.get("providerVersion")
    ):
        raise ToolError("Incompatible session receipt")
