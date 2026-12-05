"""Discover and start one loopback dashboard for a shared state directory."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

from .locking import StateLock
from .contracts import SERVER_VERSION


def state_identity(directory: Path) -> str:
    return hashlib.sha256(os.fsencode(os.path.normcase(str(directory.resolve())))).hexdigest()


def remember(path: Path, value: str) -> None:
    temporary = path.with_name(uuid.uuid4().hex + ".tmp")
    try:
        temporary.write_text(value, encoding="ascii")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def read_marker(path: Path) -> str:
    try:
        return path.read_text(encoding="ascii").strip()
    except (FileNotFoundError, UnicodeError):
        return ""


def instance_at(port: int, identity: str) -> str | None:
    if not 0 < port <= 65535:
        return None
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=.4)
    try:
        connection.request("GET", "/health")
        response = connection.getresponse()
        if response.status == 200:
            data = json.loads(response.read(1024))
            if (isinstance(data, dict) and data.get("service") == "relay-mcp-dashboard"
                    and data.get("state_id") == identity and data.get("version") == SERVER_VERSION
                    and isinstance(data.get("instance"), str)):
                return data["instance"]
    except (OSError, http.client.HTTPException, ValueError):
        pass
    finally:
        connection.close()
    return None


def background(arguments: list[str]) -> subprocess.Popen:
    options = ({"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
               if os.name == "nt" else {"start_new_session": True})
    return subprocess.Popen(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, close_fds=True, **options)


class DashboardLauncher:
    def __init__(self, directory: Path, port: int = 8765, mode: str = "auto"):
        self.directory = directory.resolve()
        self.runtime = self.directory / ".dashboard"
        self.identity = state_identity(self.directory)
        self.preferred = port
        if mode not in ("auto", "server", "off"):
            raise ValueError("RELAY_DASHBOARD 只支持 auto、server 或 off")
        self.mode = mode
        self.url = None
        self.next_check = 0.0

    def locate(self, *, try_preferred: bool) -> tuple[int, str] | None:
        raw = read_marker(self.runtime / "port")
        ports = [int(raw)] if raw.isascii() and raw.isdecimal() and len(raw) <= 5 else []
        if try_preferred and self.preferred not in ports:
            ports.append(self.preferred)
        for port in ports:
            instance = instance_at(port, self.identity)
            if instance:
                return port, instance
        return None

    def start(self) -> tuple[int, str]:
        entry = Path(__file__).resolve().parents[1] / "server_entry.py"
        child = background([sys.executable, str(entry), "--dashboard", "--managed-dashboard",
                            "--state-dir", str(self.directory), "--port", str(self.preferred)])
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and child.poll() is None:
            endpoint = self.locate(try_preferred=False)
            if endpoint:
                return endpoint
            time.sleep(.06)
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=2)
        raise OSError("本地工作台启动超时或进程已退出")

    def __call__(self) -> str | None:
        if self.mode == "off" or time.monotonic() < self.next_check:
            return self.url
        self.url = None
        self.next_check = time.monotonic() + 15  # Throttle retries when the host disallows a local service.
        self.runtime.mkdir(exist_ok=True)
        with StateLock(self.runtime):
            port, instance = self.locate(try_preferred=True) or self.start()
            self.url = f"http://127.0.0.1:{port}"
            has_desktop = (os.name == "nt" or sys.platform == "darwin"
                           or os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
            opened = self.runtime / "opened"
            if self.mode == "auto" and has_desktop and read_marker(opened) != instance:
                # A text browser or a slow OS handler must never inherit the MCP stream.
                background([sys.executable, "-m", "webbrowser", "-t", self.url])
                remember(opened, instance)
        self.next_check = time.monotonic() + 2
        return self.url
