"""Small cross-process mutex for cooperating local stdio servers."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path


class StateLock:
    """OS-backed lock; a crashed process releases its lock automatically."""

    def __init__(self, directory: Path) -> None:
        self.path = directory / ".state.lock"
        self.thread_lock = threading.RLock()

    def __enter__(self):
        self.thread_lock.acquire()
        self.fd = None
        try:
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
            self.fd = fd
            deadline = time.monotonic() + 15
            while True:
                try:
                    if os.name == "nt":
                        import msvcrt

                        # Windows accepts a byte-range lock on an empty file. Only
                        # the owner may initialize that byte for older clients.
                        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise ValueError("状态目录正忙，请稍后重试")
                    time.sleep(0.03)
            if os.fstat(fd).st_size == 0:
                os.write(fd, b"0")
            return self
        except BaseException:
            if self.fd is not None:
                os.close(self.fd)
            self.thread_lock.release()
            raise

    def __exit__(self, *_):
        try:
            os.close(self.fd)
        finally:
            self.thread_lock.release()
