"""Resolve profile membership and action requirements from the release manifest."""

from ecos_agent.contracts.loader import CONTRACT
from ecos_agent.contracts.loader import ToolSpec as ToolSpec

TOOLS = {
    t["name"]: ToolSpec.load(t)
    for group in ("canonicalTools", "optionalTools")
    for t in CONTRACT[group]
}


def profile(name: str) -> tuple[ToolSpec, ...]:
    return tuple(TOOLS[key] for key in CONTRACT["profiles"][name])


CANONICAL_TOOLS = profile("core")
(FE_CHECK,) = profile("frontend")
(GEOM_PROBE,) = profile("local-geometry")
_TUNE = TOOLS["ecc_tune_session"].input_schema["properties"]
BUDGET = {
    key: _TUNE[key]
    for key in (
        "maxRounds",
        "candidatesPerRound",
        "stagnationLimit",
        "enableStagePruning",
        "maxWallSec",
    )
}
