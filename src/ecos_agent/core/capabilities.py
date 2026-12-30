from enum import Enum


class CapabilityProfile(str, Enum):
    CORE = "core"
    FRONTEND = "frontend"
    GEOMETRY = "local-geometry"

    def __str__(self) -> str:
        return self.value


def profiles(optional: dict[str, str | None]) -> list[CapabilityProfile]:
    enabled = [CapabilityProfile.CORE]
    if optional.get("ecc_fe"):
        enabled.append(CapabilityProfile.FRONTEND)
    if optional.get("chipgeom_probe_cli"):
        enabled.append(CapabilityProfile.GEOMETRY)
    return enabled
