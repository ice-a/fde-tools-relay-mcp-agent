"""Loopback dashboard with same-origin, explicitly scoped management actions."""

from __future__ import annotations

import difflib
import base64
import errno
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import socket
import secrets
from socketserver import TCPServer
import time
from urllib.parse import parse_qs, urlsplit
import uuid

from .contracts import SERVER_VERSION, SNAPSHOT_ARTIFACT_RE
from .dashboard_runtime import read_marker, remember, state_identity
from .engine import HandoffEngine
from .knowledge import KnowledgeStore

WEB_ROOT = Path(__file__).parent / "web"
ASSETS = {
    "/": ("index.html", "text/html"), "/library": ("library.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"), "/library.js": ("library.js", "text/javascript"),
    "/style.css": ("style.css", "text/css"), "/library.css": ("library.css", "text/css"),
    "/markdown.js": ("markdown.js", "text/javascript"),
    "/evidence": ("evidence.html", "text/html"), "/evidence.js": ("evidence.js", "text/javascript"),
}
MAX_REQUEST_BYTES = 32 * 1024 * 1024


def _library_action(engine, body):
    """Browser callers can manage library contents, never choose local file paths."""
    from .server import MCPServer

    if not isinstance(body, dict) or body.keys() != {"action", "arguments"}:
        raise ValueError("Expected action and arguments")
    action, args = body["action"], body["arguments"]
    if not isinstance(action, str) or not isinstance(args, dict):
        raise ValueError("Invalid action")
    allowed = {
        "import_document": {"project", "group", "title", "url", "markdown", "source_key"},
        "create_group": {"project", "group", "public"},
        "update_document": {"document_id", "expected_version", "title", "markdown", "group", "archived", "aliases"},
        "rename_group": {"project", "group", "new_group"},
        "set_group_visibility": {"project", "group", "public"},
        "save_memory": {"project", "group", "title", "markdown", "citations", "status", "evidence", "memory_id", "expected_version", "applicability", "public_groups", "aliases"},
        "merge_memories": {"memory_ids", "expected_versions", "title", "markdown", "status", "applicability", "public_groups"},
        "review_memory_conflict": {"memory_ids", "expected_versions", "reason", "resolved"},
        "review_queue": {"project", "groups", "public_groups", "limit", "offset"},
        "start_import": {"project", "group", "urls", "renderer"},
        "read_import_job": {"job_id"},
        "list_import_jobs": {"project", "limit"},
        "retry_import": {"job_id", "item_ids"},
        "refresh_document": {"document_id", "expected_version", "renderer"},
        "import_capabilities": set(),
        "backup_library": {"project", "groups"},
        "export_group": {"project", "group"},
        "restore_library": {"content", "dry_run"},
        "set_search_aliases": {"project", "aliases"},
    }
    if action not in allowed or args.keys() - allowed[action]:
        raise ValueError("Unsupported action or argument")
    store = KnowledgeStore(engine.state_dir)
    if action in ("backup_library", "export_group", "restore_library"):
        if action == "restore_library":
            encoded = args.get("content")
            if not isinstance(encoded, str):
                raise ValueError("Backup content required")
            try:
                content = base64.b64decode(encoded, validate=True)
            except (ValueError, TypeError) as exc:
                raise ValueError("Invalid backup encoding") from exc
            return store.restore_bytes(content, dry_run=args.get("dry_run", True))
        if action == "export_group":
            args = {"project": args.get("project"), "groups": [args.get("group")]}
        content = store.backup_bytes(**args)
        if len(content) > MAX_REQUEST_BYTES * 3 // 4:
            raise ValueError("Backup exceeds browser transfer limit; use the MCP export tool")
        return {"filename": "relay-library.zip", "content": base64.b64encode(content).decode("ascii"),
                "size": len(content)}
    if action in ("start_import", "read_import_job", "list_import_jobs", "retry_import", "refresh_document", "import_capabilities"):
        from .import_jobs import ImportJobs
        jobs = ImportJobs(store)
        if action == "retry_import":
            job = jobs.read_import_job(args.get("job_id"))
            if any(row.get("source_type") == "path"
                   for row in job.get("items", [])):
                raise ValueError("Directory imports must be retried from the MCP client")
        if action == "refresh_document" and not store.read_document(args.get("document_id")).get("source_url"):
            raise ValueError("Directory documents must be refreshed from the MCP client")
        return getattr(jobs, action)(**args)
    if action == "import_document":
        return MCPServer(engine).tools[action](args)
    return getattr(store, action)(**args)


def _fields(row, names):
    return {name: row[name] for name in names.split() if name in row}


def _comparison(previous, current):
    before, after = previous["markdown"], current["markdown"]
    result = {"base_version": previous["version"], "version": current["version"]}
    result["metadata_changes"] = [
        {"field": field, "before": previous.get(field), "after": current.get(field)}
        for field in ("title", "source_url", "group", "archived", "status", "citations", "evidence", "aliases", "applicability", "conflicts")
        if previous.get(field) != current.get(field)
    ]
    if before == after:
        return {**result, "format": "unified", "diff": ""}
    old_lines, new_lines = before.splitlines(keepends=True), after.splitlines(keepends=True)
    # Keep worst-case diff work bounded for large or highly repetitive imports.
    if len(old_lines) * len(new_lines) > 4_000_000:
        return {**result, "format": "side_by_side", "before": before}
    diff = difflib.unified_diff(old_lines, new_lines, f"v{previous['version']}", f"v{current['version']}")
    # Show changes to the final newline without running adjacent lines together.
    return {**result, "format": "unified", "diff": "".join(
        line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in diff
    )}


def _library_response(path, query, store, engine):
    allowed = {
        "/api/library/groups": {"project"},
        "/api/library/search": {"project", "group", "public_group", "q", "kind", "include_inactive", "limit", "offset"},
        "/api/library/item": {"artifact", "section", "base"},
    }
    if path not in allowed:
        raise KeyError(path)
    params = parse_qs(query, keep_blank_values=True, strict_parsing=True, max_num_fields=80) if query else {}
    if params.keys() - allowed[path] or any(len(v) != 1 for k, v in params.items() if k not in ("group", "public_group")):
        raise ValueError("Unexpected parameter")

    def param(name, default=None):
        return params[name][0] if name in params else default

    if path == "/api/library/groups":
        groups = store.list_groups(project=param("project"))["groups"]
        return {"groups": [{**_fields(group, "project group"), **({"public": True} if group.get("public") else {})}
                           for group in groups]}

    if path == "/api/library/search":
        groups = params.get("group", [])
        public_groups = [json.loads(value) for value in params.get("public_group", [])]
        project = param("project")
        kind = param("kind", "all")
        inactive = param("include_inactive", "false")
        limit = int(param("limit", "20"))
        offset = int(param("offset", "0"))
        if (not project or not groups or not all(groups) or len(groups) > 32
                or kind not in ("all", "document", "memory") or inactive not in ("true", "false")
                or not 1 <= limit <= 100 or offset < 0):
            raise ValueError("Invalid search scope or filter")
        page = store.search(project, groups, query=param("q", ""), kind=kind,
                            include_inactive=inactive == "true", limit=limit, offset=offset,
                            **({"public_groups": public_groups} if public_groups else {}))
        fields = "kind document_id memory_id version title project group snippet artifact status stale archived conflicts source_unavailable needs_review"
        return {"results": [_fields(row, fields) for row in page["results"]], "next_offset": page["next_offset"]}

    match = SNAPSHOT_ARTIFACT_RE.fullmatch(param("artifact", ""))
    if not match:
        raise ValueError("Expected a versioned artifact ID")
    kind, item_id, version = match.groups()
    section = param("section")
    if section and kind != "document":
        raise ValueError("Sections belong to documents")

    def snapshot(v):
        if kind == "document":
            return store.read_document(item_id, version=v, section=section)
        return store.read_memory(item_id, version=v)

    item = snapshot(int(version))
    data = _fields(item, "kind document_id memory_id version title project group source_url markdown "
                         "sections versions artifact status stale citations evidence applicability aliases archived conflicts public_groups source_unavailable needs_review")
    data["linked_steps"] = [
        {"session_id": session["session_id"], "task": session["task"],
         "step_id": step["step_id"], "goal": step["goal"]}
        for session in engine.list_sessions()["sessions"] for step in session["steps"]
        if item["artifact"] in step.get("knowledge_artifacts", [])
    ]
    if "base" in params:
        base = int(param("base"))
        if base < 1 or section:
            raise ValueError("Compare complete versions")
        data["comparison"] = _comparison(snapshot(base), item)
    return data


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
    csrf_token = secrets.token_urlsafe(32)
    health = json.dumps({"ok": True, "service": "relay-mcp-dashboard", "version": SERVER_VERSION,
                         "state_id": state_identity(engine.state_dir), "instance": uuid.uuid4().hex}).encode()

    class Handler(BaseHTTPRequestHandler):
        def same_origin(self, *, require_origin=False):
            # A loopback bind alone does not prevent DNS rebinding.
            expected = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
            if self.headers.get("Host") not in expected:
                self.send_error(403, "Local host required")
                return False
            origin = self.headers.get("Origin")
            fetch_site = self.headers.get("Sec-Fetch-Site")
            if ((require_origin and origin is None)
                    or (origin is not None and origin != "http://" + self.headers["Host"])
                    or (fetch_site is not None and fetch_site not in ("same-origin", "none"))):
                self.send_error(403, "Same origin required")
                return False
            return True

        def send_data(self, data, mime="application/json; charset=utf-8", status=200):
            self.server.last_access = time.monotonic()
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self'; script-src 'self'; connect-src 'self'; img-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            try:
                self.wfile.write(data)
            except ConnectionError:
                # Browsers cancel in-flight polls when navigating to another record.
                pass

        def do_POST(self):
            if not self.same_origin(require_origin=True):
                return
            supplied_token = self.headers.get("X-Relay-CSRF", "")
            if not secrets.compare_digest(supplied_token, csrf_token):
                self.send_error(403, "CSRF token required")
                return
            if self.path not in ("/api/library/action", "/api/session/action"):
                self.send_error(404)
                return
            sizes = self.headers.get_all("Content-Length", [])
            if (len(sizes) != 1 or not sizes[0].isdigit() or self.headers.get("Transfer-Encoding")
                    or self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json"):
                self.send_error(400, "JSON with Content-Length required")
                return
            size = int(sizes[0])
            if size > MAX_REQUEST_BYTES:
                self.send_error(413, "Request too large")
                return
            try:
                self.connection.settimeout(15)
                raw = self.rfile.read(size)
                if len(raw) != size:
                    raise ValueError("Incomplete request")
                body = json.loads(raw)
                if self.path == "/api/library/action":
                    result = _library_action(engine, body)
                else:
                    if not isinstance(body, dict) or body.keys() != {"action", "arguments"}:
                        raise ValueError("Expected action and arguments")
                    action, args = body["action"], body["arguments"]
                    fields = {"pause_session": {"session_id", "reason"},
                              "resume_session": {"session_id", "inputs", "policy"}}
                    if (not isinstance(action, str) or action not in fields or not isinstance(args, dict)
                            or args.keys() - fields[action]):
                        raise ValueError("Unsupported session action")
                    getattr(engine, action)(**args)
                    # Session envelopes may contain private input/output. Return only the affected ID.
                    result = {"session_id": args.get("session_id"), "updated": True}
                self.send_data(json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8"))
            except (ValueError, TypeError, KeyError, FileNotFoundError) as exc:
                self.send_data(json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8"), status=400)
            except OSError:
                self.send_data(b'{"error":"Storage or connection unavailable"}', status=503)

        def do_GET(self):
            if not self.same_origin():
                return
            target = urlsplit(self.path)
            path = target.path
            if path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if path == "/api/security":
                data = json.dumps({"csrf_token": csrf_token, "max_request_bytes": MAX_REQUEST_BYTES}).encode()
                mime = "application/json; charset=utf-8"
            elif path == "/api/board":
                try:
                    data = json.dumps(engine.list_sessions(), ensure_ascii=False, allow_nan=False).encode("utf-8")
                except (OSError, ValueError):
                    self.send_error(503, "State unavailable")
                    return
                mime = "application/json; charset=utf-8"
            elif path == "/api/evidence":
                try:
                    from .evidence import EvidenceStore
                    params = parse_qs(target.query, keep_blank_values=True, strict_parsing=True, max_num_fields=2)
                    if (params.keys() - {"artifact", "file"} or "artifact" not in params
                            or any(len(values) != 1 for values in params.values())):
                        raise ValueError("Expected a stored evidence artifact")
                    result = EvidenceStore(engine).read(params["artifact"][0], file=params.get("file", [None])[0])
                    data = json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
                except (ValueError, TypeError, KeyError) as exc:
                    self.send_data(json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8"), status=400)
                    return
                except OSError:
                    self.send_error(503, "Evidence unavailable")
                    return
                mime = "application/json; charset=utf-8"
            elif path.startswith("/api/library/"):
                try:
                    result = _library_response(path, target.query, KnowledgeStore(engine.state_dir), engine)
                    data = json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
                except (KeyError, FileNotFoundError):
                    self.send_error(404, "Library item not found")
                    return
                except ValueError:
                    self.send_error(400, "Invalid library query or unavailable version")
                    return
                except OSError:
                    self.send_error(503, "Library unavailable")
                    return
                mime = "application/json; charset=utf-8"
            elif path == "/health":
                data, mime = health, "application/json"
            elif path in ASSETS:
                name, mime = ASSETS[path]
                data = (WEB_ROOT / name).read_bytes()
                mime += "; charset=utf-8"
            else:
                self.send_error(404)
                return
            self.send_data(data, mime)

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
