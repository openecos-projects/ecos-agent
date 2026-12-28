"""Drain worker output while the control loop checks budgets and cancellation."""

import subprocess
from threading import Thread
from typing import BinaryIO

_LIMIT = 16 * 1024


class RunOutput:
    def __init__(self, process: subprocess.Popen):
        self.buffers: list[bytearray] = []
        self.threads = []
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                buf = bytearray()
                self.buffers.append(buf)
                thread = Thread(target=self._drain, args=(stream, buf), daemon=True)
                self.threads.append(thread)
                thread.start()

    @staticmethod
    def _drain(stream: BinaryIO, data: bytearray) -> None:
        with stream:
            while chunk := stream.read(65536):
                if len(data) < _LIMIT:
                    data.extend(chunk[: _LIMIT - len(data)])

    def text(self) -> str:
        for thread in self.threads:
            thread.join(0.5)
        return b"\n".join(self.buffers).decode("utf-8", errors="replace")
