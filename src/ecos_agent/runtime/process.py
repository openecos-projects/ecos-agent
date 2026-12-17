"""Drain both streams concurrently with a fixed memory ceiling per stream."""

import os
import signal
import subprocess
import time
from contextlib import suppress
from pathlib import Path
from threading import Thread
from typing import BinaryIO, Literal

from ecos_agent.security.environment import child_environment


def stop_child(child: subprocess.Popen, grace: float = 0.25) -> None:
    if os.name == "posix":
        with suppress(ProcessLookupError):
            os.killpg(child.pid, signal.SIGTERM)
            time.sleep(grace)
            os.killpg(child.pid, signal.SIGKILL)
    else:
        child.terminate()
        try:
            child.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            child.kill()
    child.wait()


def run_bounded(
    argv: list[str],
    *,
    timeout: float,
    cwd: Path | None = None,
    role: str = "backend",
    limit: int = 4 * 1024 * 1024,
    input_text: str | None = None,
    shell: Literal[False] = False,
) -> subprocess.CompletedProcess[str]:
    if shell or limit < 1:
        raise ValueError("Invalid process options")
    deadline = time.monotonic() + timeout
    child = subprocess.Popen(
        argv,
        cwd=cwd,
        env=child_environment(role),
        start_new_session=os.name == "posix",
        stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        shell=False,
    )
    out, err = bytearray(), bytearray()

    def drain(stream: BinaryIO, buf: bytearray):
        with stream:
            while data := stream.read(65536):
                if len(buf) <= limit:
                    buf.extend(data[: limit + 1 - len(buf)])

    def feed():
        if child.stdin is not None and input_text is not None:
            with suppress(BrokenPipeError), child.stdin:
                child.stdin.write(input_text.encode())

    threads = [
        Thread(target=drain, args=(child.stdout, out), daemon=True),
        Thread(target=drain, args=(child.stderr, err), daemon=True),
    ]
    if input_text is not None:
        threads.append(Thread(target=feed, daemon=True))
    for thread in threads:
        thread.start()
    try:
        child.wait(timeout=timeout)
        for thread in threads:
            thread.join(max(0, deadline - time.monotonic()))
            if thread.is_alive():
                raise subprocess.TimeoutExpired(argv, timeout)
    except BaseException:
        stop_child(child)
        for thread in threads:
            thread.join(0.5)
        raise

    def decode(buf: bytearray) -> str:
        return buf[:limit].decode("utf-8", "replace") + (
            "\n[truncated]" if len(buf) > limit else ""
        )

    return subprocess.CompletedProcess(argv, child.returncode, decode(out), decode(err))
