"""Keep a durable executable identity for clients and detached workers."""

import os
import subprocess
import sys
from pathlib import Path
from threading import Thread

from ecos_agent.security.environment import child_environment


def agent_command() -> list[str]:
    configured = os.getenv("ECOS_AGENT_BIN")
    if configured:
        entry = Path(configured).expanduser().absolute()
        if not entry.is_file() or (entry.suffix != ".pyz" and not os.access(entry, os.X_OK)):
            raise ValueError("ECOS_AGENT_BIN unavailable")
    else:
        entry = Path(sys.argv[0]).absolute()
    python = os.path.abspath(sys.executable)
    if getattr(sys, "frozen", False) and not configured:
        command = [python]
    elif entry.suffix == ".pyz":
        command = [python, "-I", str(entry)]
    elif configured or entry.name in ("ecos-agent", "ecos-agent.exe"):
        command = [str(entry)]
    else:
        command = [python, "-I", "-m", "ecos_agent"]
    if any("/.mount_" in part for part in command):
        raise ValueError("Set ECOS_AGENT_BIN to a persistent installation outside the AppImage")
    return command


def launch_worker(project: Path, session_id: str, binary: str | None) -> int:
    argv = [
        *agent_command(),
        "_tune-worker",
        "--project",
        str(project.resolve()),
        "--session-id",
        session_id,
    ]
    if binary:
        argv.extend(("--ecc-bin", os.path.abspath(binary)))
    child = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        env=child_environment("worker"),
    )
    Thread(target=child.wait, daemon=True).start()
    return child.pid
