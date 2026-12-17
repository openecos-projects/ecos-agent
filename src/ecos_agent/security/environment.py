"""Build a fresh environment for each external command."""

import os
import sys

from ecos_agent.runtime.discovery import trusted_path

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


def child_environment(role: str = "backend") -> dict[str, str]:
    keys = _COMMON.copy()
    if role in ("backend", "worker"):
        keys.update(_BACKEND)
    if role in ("frontend", "worker"):
        keys.update(_FRONTEND)
    if role == "worker":
        keys.add("ECC_TUNE_PLANNER_BIN")
    env = {key: os.environ[key] for key in keys if key in os.environ}
    env.update(PATH=trusted_path(), PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1")
    original = os.environ.get("LD_LIBRARY_PATH_ORIG")
    if original is None and not getattr(sys, "frozen", False):
        original = os.environ.get("LD_LIBRARY_PATH")
    if original:
        env["LD_LIBRARY_PATH"] = original
    return env
