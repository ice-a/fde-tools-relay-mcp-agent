"""Loopback-only, read-only dashboard. No third-party runtime or CDN required."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from .engine import HandoffEngine

WEB_ROOT = Path(__file__).parent / "web"


def create_dashboard(engine: HandoffEngine, port: int = 8765) -> ThreadingHTTPServer:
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
                data, mime = b'{"ok":true}', "application/json"
            elif path in ("/", "/app.js", "/style.css"):
                name = {"/": "index.html", "/app.js": "app.js", "/style.css": "style.css"}[path]
                data = (WEB_ROOT / name).read_bytes()
                mime = {"/": "text/html; charset=utf-8", "/app.js": "text/javascript; charset=utf-8",
                        "/style.css": "text/css; charset=utf-8"}[path]
            else:
                self.send_error(404)
                return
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

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def serve_dashboard(engine: HandoffEngine, port: int = 8765) -> None:
    server = create_dashboard(engine, port)
    print(f"Relay dashboard: http://127.0.0.1:{server.server_port}", flush=True)
    print(f"Shared state: {engine.state_dir.resolve()}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
