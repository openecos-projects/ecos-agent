"""Resolve managed executables first. Never search relative PATH entries."""

import os
import shutil
import sys
from pathlib import Path

from ecos_agent.security.environment import (
    in_bundle,
    placeopt_overrides,
    runtime_overrides,
    trusted_path,
)


def executable(value: str) -> str | None:
    if not value:
        return None
    expanded = os.path.expanduser(value)
    if os.path.dirname(expanded):
        return shutil.which(os.path.abspath(expanded))
    return shutil.which(expanded, path=trusted_path())


def resolve_ecc_bin(override: str | None = None) -> tuple[str, ...]:
    managed = os.environ.get("ECOS_ECC_BIN")
    path = executable(override or managed or "ecc")
    if (
        path
        and getattr(sys, "frozen", False)
        and Path(path).resolve() == Path(sys.executable).resolve()
    ):
        path = None
    if not path:
        if override:
            raise ValueError("--ecc-bin must identify an executable ECC CLI")
        return ()
    return (path,)


def discover(engine: str) -> str | None:
    candidates = []
    if engine == "ecc-placeopt":
        overrides = placeopt_overrides()
        candidates.append(overrides.get("ECC_PLACEOPT_BINARY", ""))
        if root := overrides.get("CHIPCOMPILER_ECC_PLACEOPT_ROOT"):
            candidates.append(str(Path(root) / "bin" / engine))
        rt_overrides = runtime_overrides()
        for key in ("ECOS_RUNTIME_ROOT", "CHIPCOMPILER_RUNTIME_ROOT"):
            if root := rt_overrides.get(key):
                candidates.append(str(Path(root) / "ecc-placeopt" / "bin" / engine))
    elif engine == "ecc-fe":
        candidates.append(os.getenv("ECOS_FE_CLI", ""))
        for key in ("ECOS_FE_COMPILER_ROOT", "CHIPCOMPILER_ECC_FE_ROOT"):
            if root := os.getenv(key):
                candidates.extend(
                    str(Path(root) / folder / engine) for folder in ("bin", ".venv/bin", "")
                )
    elif engine == "slang":
        candidates.append(os.getenv("ECOS_SLANG", ""))
    if engine in {"slang", "verilator", "iverilog", "vvp"}:
        if cad := os.getenv("CHIPCOMPILER_OSS_CAD_DIR"):
            candidates.append(str(Path(cad) / "bin" / engine))
        candidates.extend(
            f"/opt/ecos/fastcheck/{folder}{engine}"
            for folder in (engine + "/bin/", engine + "/", "bin/", "")
        )
        candidates.append("/opt/ecos/oss-cad-suite/bin/" + engine)
    for candidate in [*candidates, engine]:
        path = executable(candidate)
        # A managed bin directory or PATH entry can contain links into the bundle.
        if path and not in_bundle(Path(path)):
            return path
    return None


def discover_optional_tools() -> dict[str, str | None]:
    return {
        "ecc_fe": discover("ecc-fe"),
        "chipgeom_probe_cli": discover("chipgeom-probe-cli") or discover("chipgeom-probe"),
    }
