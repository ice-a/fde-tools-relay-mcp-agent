"""Loopback-only, read-only dashboard. No third-party runtime or CDN required."""

from __future__ import annotations

import errno
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import socket
from socketserver import TCPServer
import time
from urllib.parse import urlsplit
import uuid

from .engine import HandoffEngine
from .dashboard_runtime import read_marker, remember, state_identity

WEB_ROOT = Path(__file__).parent / "web"


class LoopbackServer(ThreadingHTTPServer):
    # SO_REUSEADDR on Windows can bind a second listener on another app's port.
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        # The address is always numeric loopback; a reverse DNS lookup is unnecessary.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address


def create_dashboard(engine: HandoffEngine, port: int = 8765) -> ThreadingHTTPServer:
    health = json.dumps({"ok": True, "service": "relay-mcp-dashboard",
                         "state_id": state_identity(engine.state_dir), "instance": uuid.uuid4().hex}).encode()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            # A loopback bind alone does not prevent DNS rebinding.
            expected = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
            if self.headers.get("Host") not in expected:
                self.send_error(403, "Local host required")
                return
            path = urlsplit(self.path).path
            if path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if path == "/api/board":
                try:
                    data = json.dumps(engine.list_sessions(), ensure_ascii=False, allow_nan=False).encode("utf-8")
                except (OSError, ValueError):
                    self.send_error(503, "State unavailable")
                    return
                mime = "application/json; charset=utf-8"
            elif path == "/health":
                data, mime = health, "application/json"
            elif path in ("/", "/app.js", "/style.css"):
                name = {"/": "index.html", "/app.js": "app.js", "/style.css": "style.css"}[path]
                data = (WEB_ROOT / name).read_bytes()
                mime = {"/": "text/html; charset=utf-8", "/app.js": "text/javascript; charset=utf-8",
                        "/style.css": "text/css; charset=utf-8"}[path]
            else:
                self.send_error(404)
                return
            self.server.last_access = time.monotonic()
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self'; script-src 'self'; connect-src 'self'; img-src 'self'; frame-ancestors 'none'")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_):
            pass

    return LoopbackServer(("127.0.0.1", port), Handler)


def serve_dashboard(engine: HandoffEngine, port: int = 8765, *, managed: bool = False) -> None:
    try:
        server = create_dashboard(engine, port)
    except OSError as exc:
        occupied = exc.errno in (errno.EADDRINUSE, errno.EACCES) or getattr(exc, "winerror", None) in (10013, 10048)
        if not managed or not occupied:
            raise
        server = create_dashboard(engine, 0)
    try:
        runtime = engine.state_dir / ".dashboard"
        runtime.mkdir(exist_ok=True)
        remember(runtime / "port", str(server.server_port))
        if managed:
            server.timeout = 2
            server.last_access = time.monotonic()
            while (time.monotonic() - server.last_access < 1800
                   and read_marker(runtime / "port") == str(server.server_port)):
                server.handle_request()
        else:
            print(f"Relay dashboard: http://127.0.0.1:{server.server_port}", flush=True)
            print(f"Shared state: {engine.state_dir.resolve()}", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
