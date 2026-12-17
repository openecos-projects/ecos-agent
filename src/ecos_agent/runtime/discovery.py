"""Resolve managed executables first. Never search relative PATH entries."""

import os
import shutil
import stat
import sys
from pathlib import Path


def trusted_path() -> str:
    entries = []
    for entry in os.get_exec_path():
        path = Path(entry)
        try:
            if (
                path.is_absolute()
                and path.resolve() != Path.cwd()
                and not path.stat().st_mode & stat.S_IWOTH
            ):
                entries.append(entry)
        except OSError:
            continue
    return os.pathsep.join(entries)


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
    if engine == "ecc-fe":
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
    return next(
        (path for candidate in [*candidates, engine] if (path := executable(candidate))), None
    )


def discover_optional_tools() -> dict[str, str | None]:
    return {
        "ecc_fe": discover("ecc-fe"),
        "chipgeom_probe_cli": discover("chipgeom-probe-cli") or discover("chipgeom-probe"),
    }
