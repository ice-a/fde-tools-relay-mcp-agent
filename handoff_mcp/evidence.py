"""Immutable local evidence bundles and bounded external process execution."""

from __future__ import annotations

import hashlib
import base64
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone


MAX_LOG = 2 * 1024 * 1024
MAX_FILE = 32 * 1024 * 1024


def _windows_job(process):
    """Keep descendants attached to the invocation, including after its parent exits."""
    import ctypes
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64),
                    ("flags", wintypes.DWORD), ("minimum_working_set", ctypes.c_size_t),
                    ("maximum_working_set", ctypes.c_size_t), ("active_processes", wintypes.DWORD),
                    ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD)]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [("basic", BasicLimits), ("io_counters", ctypes.c_uint64 * 6),
                    ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
                    ("peak_process_memory", ctypes.c_size_t), ("peak_job_memory", ctypes.c_size_t)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    job = kernel.CreateJobObjectW(None, None)
    limits = ExtendedLimits()
    limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not job:
        return None
    if not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)) or not kernel.AssignProcessToJobObject(job, int(process._handle)):
        kernel.CloseHandle(job)
        return None
    def close(exit_code=None):
        if exit_code is not None:
            kernel.TerminateJobObject(job, exit_code)
        kernel.CloseHandle(job)
    return close


def file_hash(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def run_command(argv, cwd=None, timeout=120):
    if not isinstance(argv, list) or not argv or any(not isinstance(s, str) or "\0" in s for s in argv):
        raise ValueError("command 必须是非空参数数组")
    if type(timeout) is not int or not 1 <= timeout <= 3600:
        raise ValueError("timeout 必须为 1–3600 秒")
    if cwd is not None and not Path(cwd).is_dir():
        raise ValueError("工作目录不存在")
    executable = shutil.which(argv[0])
    if not executable:
        raise ValueError(f"工具未安装或不在 PATH 中: {argv[0]}")
    started = time.monotonic()
    kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    process = subprocess.Popen([executable, *argv[1:]], cwd=cwd, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs)
    close_job = _windows_job(process) if os.name == "nt" else None
    try:
        buffers = [bytearray(), bytearray()]
        sizes = [0, 0]

        def consume(stream, index):
            with stream:
                while block := stream.read(65536):
                    sizes[index] += len(block)
                    available = MAX_LOG - len(buffers[index])
                    if available > 0:
                        buffers[index].extend(block[:available])

        readers = [threading.Thread(target=consume, args=(stream, i), daemon=True)
                   for i, stream in enumerate((process.stdout, process.stderr))]
        for thread in readers:
            thread.start()
        timed_out = False
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            if close_job:
                close_job(124)
                close_job = None
            elif os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NO_WINDOW, timeout=15)
            else:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            process.kill()
            process.wait()
        # An invocation must not leave descendants holding inherited output pipes.
        if close_job:
            close_job()
            close_job = None
        elif os.name != "nt":
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        for thread in readers:
            thread.join(timeout=5)
        return {"command": argv, "executable": executable, "cwd": str(Path(cwd).resolve()) if cwd else None,
                "exit_code": process.returncode, "timed_out": timed_out,
                "elapsed_ms": round((time.monotonic() - started) * 1000),
                "stdout": buffers[0].decode("utf-8", errors="replace"),
                "stderr": buffers[1].decode("utf-8", errors="replace"),
                "output_incomplete": any(thread.is_alive() for thread in readers),
                "truncated": any(size > MAX_LOG for size in sizes)}
    finally:
        if close_job:
            close_job()
        if process.poll() is None:
            process.kill()
            process.wait()


class EvidenceStore:
    def __init__(self, engine):
        self.engine = engine
        self.directory = engine.state_dir / "evidence"

    def validate_link(self, session_id=None, step_id=None):
        if bool(session_id) != bool(step_id):
            raise ValueError("session_id 和 step_id 必须同时提供")
        if session_id:
            self.engine.get_step(session_id, step_id)

    def save(self, kind, title, result, files=None, session_id=None, step_id=None):
        self.validate_link(session_id, step_id)
        self.directory.mkdir(parents=True, exist_ok=True)
        artifact_id = uuid.uuid4().hex
        destination = self.directory / artifact_id
        temporary = Path(tempfile.mkdtemp(prefix=".pending-", dir=self.directory))
        try:
            manifest = []
            for name, content in (files or {}).items():
                if not re.fullmatch(r"[A-Za-z0-9_.-]{1,180}", name) or name in (".", "..", "record.json"):
                    raise ValueError("证据文件名无效")
                data = content.encode("utf-8") if isinstance(content, str) else content
                if len(data) > MAX_FILE:
                    raise ValueError("单个证据文件超过 32 MiB")
                (temporary / name).write_bytes(data)
                manifest.append({"name": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
            record = {"artifact_id": artifact_id, "artifact": f"relay:evidence:{artifact_id}",
                      "kind": kind, "title": title, "created_at": datetime.now(timezone.utc).isoformat(),
                      "result": result, "files": manifest, "session_id": session_id, "step_id": step_id}
            (temporary / "record.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.rename(destination)
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)
        if session_id:
            with self.engine._lock:
                session = self.engine._load(session_id)
                step = self.engine._find_step(session, step_id)
                step.setdefault("analysis_artifacts", []).append(record["artifact"])
                self.engine._save(session)
        return record

    def read(self, artifact_id, file=None):
        artifact_id = artifact_id.removeprefix("relay:evidence:")
        if not re.fullmatch(r"[0-9a-f]{32}", artifact_id):
            raise ValueError("artifact_id 无效")
        directory = self.directory / artifact_id
        try:
            record = json.loads((directory / "record.json").read_text(encoding="utf-8"))
        except OSError as exc:
            raise ValueError("证据不存在") from exc
        for item in record["files"]:
            if Path(item["name"]).name != item["name"] or file_hash(directory / item["name"]) != item["sha256"]:
                raise ValueError("证据文件哈希校验失败")
        if file is not None:
            if file not in {item["name"] for item in record["files"]}:
                raise ValueError("证据文件不存在")
            data = (directory / file).read_bytes()
            try:
                content = data.decode("utf-8")
                if "\0" in content:
                    raise UnicodeError("binary file")
                record.update(content=content, content_encoding="utf-8")
            except UnicodeError:
                record.update(content=base64.b64encode(data).decode("ascii"), content_encoding="base64")
        return record
