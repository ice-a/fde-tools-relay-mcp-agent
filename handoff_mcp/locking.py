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
        self.file = None
        try:
            handle = open(self.path, "a+b")
            self.file = handle
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            deadline = time.monotonic() + 15
            while True:
                try:
                    handle.seek(0)
                    if os.name == "nt":
                        import msvcrt

                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return self
                except OSError:
                    if time.monotonic() >= deadline:
                        raise ValueError("状态目录正忙，请稍后重试")
                    time.sleep(0.03)
        except BaseException:
            if self.file is not None:
                self.file.close()
            self.thread_lock.release()
            raise

    def __exit__(self, *_):
        try:
            self.file.close()
        finally:
            self.thread_lock.release()
