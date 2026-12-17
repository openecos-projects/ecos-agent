"""Opt-in route for a host owning durable sessions. Never retry with a new owner."""

from collections.abc import Callable
from dataclasses import dataclass

from ecos_agent.core.models import Arguments

from .provider import require_owner


@dataclass(frozen=True)
class DelegatedProvider:
    provider: str
    lookup: Callable[[str], Arguments]
    dispatch: Callable[[Arguments], Arguments]

    def call(self, args: Arguments) -> Arguments:
        if args["action"] in ("status", "cancel"):
            require_owner(self.lookup(args["sessionId"]), self.provider)
        result = self.dispatch(args)
        for receipt in result["sessions"] if args["action"] == "list" else [result]:
            require_owner(receipt, self.provider)
        return result
