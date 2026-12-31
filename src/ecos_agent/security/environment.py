"""Build a fresh environment for each external command."""

import os
import stat
import sys
from pathlib import Path

_COMMON = {
    "HOME",
    "USER",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "TEMP",
    "TMP",
    "SYSTEMROOT",
    "PATHEXT",
    "XDG_CACHE_HOME",
    "XDG_DATA_HOME",
    "XDG_CONFIG_HOME",
    "UV_CACHE_DIR",
    "UV_PYTHON_INSTALL_DIR",
    "UV_NO_SYNC",
    "UV_FROZEN",
    "CHIPCOMPILER_OSS_CAD_DIR",
}
_BACKEND = {
    "ECC_PDK_ROOT",
    "PDK_ROOT",
    "CHIPCOMPILER_ECC_FE_ROOT",
    "CHIPCOMPILER_ECC_TOOLS_ROOT",
    "ECC_TOOLS_ROOT",
}
_FRONTEND = {
    "ECOS_FE_PYTHON",
    "ECOS_FE_COMPILER_ROOT",
    "ECOS_FE_CLI",
    "ECOS_SLANG",
    "CHIPCOMPILER_ECC_FE_ROOT",
}


def in_bundle(path: Path) -> bool:
    bundle = getattr(sys, "_MEIPASS", None)
    return bool(bundle and path.resolve().is_relative_to(Path(bundle).resolve()))


def placeopt_overrides() -> dict[str, str]:
    """Keep discovery and ECC children on the same absolute host settings."""
    return {
        key: value
        for key in ("ECC_PLACEOPT_BINARY", "CHIPCOMPILER_ECC_PLACEOPT_ROOT")
        if (value := os.getenv(key)) and os.path.isabs(value) and not in_bundle(Path(value))
    }


def trusted_path() -> str:
    entries = []
    for entry in os.get_exec_path():
        path = Path(entry)
        try:
            if (
                path.is_absolute()
                and path.resolve() != Path.cwd()
                and not in_bundle(path)
                and not path.stat().st_mode & stat.S_IWOTH
            ):
                entries.append(entry)
        except OSError:
            continue
    return os.pathsep.join(entries)


def child_environment(role: str = "backend") -> dict[str, str]:
    keys = _COMMON.copy()
    if role in ("backend", "worker"):
        keys.update(_BACKEND)
    if role in ("frontend", "worker"):
        keys.update(_FRONTEND)
    if role == "worker":
        keys.add("ECC_TUNE_PLANNER_BIN")
    env = {key: os.environ[key] for key in keys if key in os.environ}
    # ECC derives defaults from CPU affinity unless the trusted host supplied
    # a thread budget. Keep it consistent across fork, apply and detached runs.
    if role in ("backend", "worker"):
        env.update(placeopt_overrides())
        threads = os.environ.get("ECC_THREADS", "").strip()
        if threads.isascii() and threads.isdigit() and threads.strip("0"):
            env["ECC_THREADS"] = threads
        if os.environ.get("ECC_TUNING_VERIFY_INPUTS") == "1":
            env["ECC_TUNING_VERIFY_INPUTS"] = "1"
    env.update(PATH=trusted_path(), PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1")
    original = os.environ.get("LD_LIBRARY_PATH_ORIG")
    if original is None and not getattr(sys, "frozen", False):
        original = os.environ.get("LD_LIBRARY_PATH")
    if original:
        env["LD_LIBRARY_PATH"] = original
    return env
