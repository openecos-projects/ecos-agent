from dataclasses import dataclass
from pathlib import Path

from .capabilities import CapabilityProfile
from .models import PolicyTier


@dataclass(frozen=True)
class ExecutionContext:
    project_root: Path
    policy: PolicyTier
    budget: int
    profiles: tuple[CapabilityProfile, ...]
