"""MCP stdio server：实现生命周期协商、协作与安装维护工具。

遵循 MCP 2025-06-18：tools/list 暴露 name/description/inputSchema/outputSchema；
tools/call 返回 content 文本块 + structuredContent；协议错误用 JSON-RPC error，
工具执行错误用 result.isError=true。
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

from .contracts import (
    PROTOCOL_VERSION,
    SERVER_NAME,
    SERVER_VERSION,
    SUPPORTED_PROTOCOL_VERSIONS,
    TOOL_DEFINITIONS,
    validate_tool_arguments,
)
from .engine import HandoffEngine
from .knowledge import KnowledgeStore
from .evidence import EvidenceStore
from .development import DevelopmentTools
from .web_analysis import WebAnalysisTools
from .mobile_analysis import MobileAnalysisTools
from .templates import build_template, knowledge_scope, list_templates
from .web_import import fetch_document, normalize_url

JSONRPC_PARSE_ERROR = -32700
JSONRPC_INVALID_REQUEST = -32600
JSONRPC_METHOD_NOT_FOUND = -32601
JSONRPC_INVALID_PARAMS = -32602
JSONRPC_INTERNAL_ERROR = -32603


def _log(message: str) -> None:
    """所有日志走 stderr，避免污染 MCP stdio 帧。"""
    print(f"[{SERVER_NAME}] {message}", file=sys.stderr, flush=True)


class MCPServer:
    def __init__(self, engine: HandoffEngine, dashboard: Callable[[], str | None] | None = None) -> None:
        self.engine = engine
        self.library = KnowledgeStore(engine.state_dir)
        from .import_jobs import ImportJobs
        self.imports = ImportJobs(self.library)
        self.evidence = EvidenceStore(engine)
        self.development = DevelopmentTools(self.evidence)
        self.web_analysis = WebAnalysisTools(self.evidence)
        self.mobile = MobileAnalysisTools(self.evidence)
        self.dashboard = dashboard
        self.library_tools = {
            "create_knowledge_group": self.library.create_group,
            "list_knowledge_groups": self.library.list_groups,
            "import_document": self._import_document,
            "read_document": self.library.read_document,
            "search_knowledge": self.library.search,
            "save_memory": self.library.save_memory,
            "read_memory": self.library.read_memory,
            "list_task_templates": list_templates,
            "pause_session": engine.pause_session,
            "resume_session": engine.resume_session,
            "update_document": self.library.update_document,
            "rename_knowledge_group": self.library.rename_group,
            "set_group_visibility": self.library.set_group_visibility,
            "merge_memories": self.library.merge_memories,
            "review_memory_conflict": self.library.review_memory_conflict,
            "library_review_queue": self.library.review_queue,
            "backup_library": self.library.backup_library,
            "restore_library": self.library.restore_library,
            "export_group": self.library.export_group,
            "set_search_aliases": self.library.set_search_aliases,
            "start_import": self.imports.start_import,
            "retry_import": self.imports.retry_import,
            "read_import_job": self.imports.read_import_job,
            "list_import_jobs": self.imports.list_import_jobs,
            "refresh_document": self.imports.refresh_document,
            "import_capabilities": self.imports.import_capabilities,
            "tool_environment": self.development.tool_environment,
            "manage_worktree": self.development.manage_worktree,
            "capture_code_diff": self.development.capture_code_diff,
            "run_tests": self.development.run_tests,
            "read_evidence": self.evidence.read,
            "import_browser_capture": self.web_analysis.import_browser_capture,
            "record_javascript": self.web_analysis.record_javascript,
            "replay_parser": self.web_analysis.replay_parser,
            "inspect_mobile_sample": self.mobile.inspect_mobile_sample,
            "run_mobile_tool": self.mobile.run_mobile_tool,
            "import_mobile_artifact": self.mobile.import_mobile_artifact,
            "compare_mobile_samples": self.mobile.compare_mobile_samples,
        }
        self.library_schemas = {tool["name"]: tool["inputSchema"] for tool in TOOL_DEFINITIONS
                                if tool["name"] in self.library_tools}
        self.tools: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "start_session": self._start_session,
            "get_next_step": self._get_next_step,
            "report_primary_result": self._report_primary_result,
            "delegate_step": self._delegate_step,
            "review_handoff": self._review_handoff,
            "get_step": self._get_step,
            "session_status": self._session_status,
            "abort_session": self._abort_session,
            "claim_next_step": self._claim_next_step,
            "update_step_progress": lambda args: self.engine.update_step_progress(**args),
            "list_sessions": lambda args: self.engine.list_sessions(),
            "update_relay": self._update_relay,
            **{name: (lambda args, method=handler: method(**args))
               for name, handler in self.library_tools.items()},
        }
        self.initialized = False
        self.negotiated_version = PROTOCOL_VERSION

    # ---------- 参数校验 ----------

    @staticmethod
    def _require(args: dict[str, Any], *names: str) -> None:
        missing = [name for name in names if name not in args]
        if missing:
            raise ValueError(f"缺少必填参数: {', '.join(missing)}")

    @staticmethod
    def _string(args: dict[str, Any], name: str) -> str:
        value = args.get(name)
        if not isinstance(value, str) or not value:
            raise ValueError(f"参数 {name} 必须是非空字符串")
        return value

    # ---------- 工具实现 ----------

    @staticmethod
    def _update_relay(args: dict[str, Any]) -> dict[str, Any]:
        mode = args.get("mode", "check")
        if args.keys() - {"mode"} or mode not in ("check", "apply"):
            raise ValueError("update_relay 只接受 mode=check 或 apply")
        root = Path(__file__).resolve().parents[1]
        # The registered entry can pass through a shared skills junction. Its logical
        # parent owns install.json even when the source files live on another path.
        entry = Path(sys.argv[0]).absolute()
        if entry.name == "server_entry.py" and entry.resolve().parent == root:
            root = entry.parent
        if not (root / ".relay-install.json").is_file() or root.parent.name != "skills":
            raise ValueError("当前 MCP 从源码运行。如需更新共享安装，请在新版源码运行 scripts/setup.py update --source .")
        command = [sys.executable, "-X", "utf8", str(root / "scripts/setup.py"),
                   "update", "--agents-dir", str(root.parent.parent)]
        if mode == "check":
            command.append("--check")
        result = subprocess.run(command, cwd=root, capture_output=True, text=True, encoding="utf-8", timeout=120)
        if result.returncode:
            raise ValueError(result.stderr.strip() or "更新器执行失败")
        info = json.loads(result.stdout)
        info["restart_required"] |= info["installed_version"] != SERVER_VERSION
        return info

    def _start_session(self, args: dict[str, Any]) -> dict[str, Any]:
        self._require(args, "task")
        task = self._string(args, "task")
        knowledge = None
        if "template" in args:
            if "steps" in args:
                raise ValueError("steps 和 template 只能选择一个")
            self._require(args, "project")
            steps, knowledge = build_template(args["template"], task, args["project"],
                                              args.get("groups"), args.get("context", {}))
        else:
            self._require(args, "steps")
            steps = args["steps"]
            if "context" in args:
                raise ValueError("context 适用于模板，自定义步骤用 input.payload")
            if "project" in args or "groups" in args:
                self._require(args, "project", "groups")
                knowledge = knowledge_scope(args["project"], args["groups"])
        policy = args.get("policy")
        if args.get("public_groups"):
            if not knowledge:
                raise ValueError("公共组需要 project 和 groups 或模板")
            # Search validates visibility and explicit project/group selection.
            self.library.search(knowledge["project"], knowledge["groups"], public_groups=args["public_groups"], limit=1)
            knowledge["public_groups"] = args["public_groups"]
        session_id = args.get("session_id")
        if session_id is not None and not isinstance(session_id, str):
            raise ValueError("session_id 必须是字符串")
        return self.engine.start_session(task, steps, policy, session_id,
                                         args.get("execution_mode", "sequential"), knowledge=knowledge)

    def _import_document(self, *, project: str, group: str, title: str | None = None,
                         url: str | None = None, markdown: str | None = None,
                         source_key: str | None = None) -> dict:
        scope = knowledge_scope(project, [group])
        if title is not None and (not isinstance(title, str) or not 1 <= len(title.strip()) <= 512):
            raise ValueError("title 需为 1–512 个字符")
        if source_key is not None and (not isinstance(source_key, str) or not 1 <= len(source_key.strip()) <= 4096):
            raise ValueError("source_key 需为 1–4096 个字符")
        requested_url = normalize_url(url) if url is not None else None
        source_url = requested_url
        if markdown is None:
            if requested_url is None:
                raise ValueError("请提供 url 或 markdown")
            fetched_title, markdown, source_url = fetch_document(requested_url)
            title = title or fetched_title[:512]
        elif not isinstance(markdown, str) or not markdown.strip():
            raise ValueError("markdown 需有正文")
        if not title:
            heading = re.search(r"^ {0,3}#{1,6}[ \t]+(.+?)\s*$", markdown, re.MULTILINE)
            title = (heading.group(1).strip() if heading else source_key or requested_url or "")[:512]
        if not title:
            raise ValueError("此 Markdown 没有标题，请提供 title 或 source_key")
        # The submitted URL identifies the source even when its redirect destination changes.
        identity = source_key or requested_url or title
        return self.library.store_document(project=scope["project"], group=scope["groups"][0],
                                           title=title, markdown=markdown, source_key=identity,
                                           source_url=source_url)

    def _claim_next_step(self, args: dict[str, Any]) -> dict[str, Any]:
        self._require(args, "session_id", "agent_id")
        return self.engine.claim_next_step(self._string(args, "session_id"), self._string(args, "agent_id"),
                                           role=args.get("role", ""), model=args.get("model", ""),
                                           lease_seconds=args.get("lease_seconds", 900))

    def _get_next_step(self, args: dict[str, Any]) -> dict[str, Any]:
        self._require(args, "session_id")
        return self.engine.get_next_step(self._string(args, "session_id"))

    def _report_primary_result(self, args: dict[str, Any]) -> dict[str, Any]:
        self._require(args, "session_id", "step_id", "result")
        status = args.get("status")
        if status is not None and status not in ("success", "refused", "inability", "error"):
            raise ValueError("status 只能是 success / refused / inability / error")
        error = args.get("error")
        if error is not None and not isinstance(error, dict):
            raise ValueError("error 必须是对象")
        return self.engine.report_primary_result(
            self._string(args, "session_id"),
            self._string(args, "step_id"),
            args["result"],
            status=status,
            reason=args.get("reason"),
            error=error,
            agent_id=args.get("agent_id"),
            claim_token=args.get("claim_token"),
        )

    def _delegate_step(self, args: dict[str, Any]) -> dict[str, Any]:
        self._require(args, "session_id", "step_id")
        reason = args.get("reason", "")
        feedback = args.get("feedback", "")
        if not isinstance(reason, str) or not isinstance(feedback, str):
            raise ValueError("reason 与 feedback 必须是字符串")
        return self.engine.delegate_step(
            self._string(args, "session_id"),
            self._string(args, "step_id"),
            reason=reason,
            feedback=feedback,
            agent_id=args.get("agent_id"),
            claim_token=args.get("claim_token"),
        )

    def _review_handoff(self, args: dict[str, Any]) -> dict[str, Any]:
        self._require(args, "session_id", "step_id", "decision")
        feedback = args.get("feedback", "")
        if not isinstance(feedback, str):
            raise ValueError("feedback 必须是字符串")
        return self.engine.review_handoff(
            self._string(args, "session_id"),
            self._string(args, "step_id"),
            self._string(args, "decision"),
            feedback,
            agent_id=args.get("agent_id"),
            claim_token=args.get("claim_token"),
        )

    def _get_step(self, args: dict[str, Any]) -> dict[str, Any]:
        self._require(args, "session_id", "step_id")
        return self.engine.get_step(
            self._string(args, "session_id"), self._string(args, "step_id")
        )

    def _session_status(self, args: dict[str, Any]) -> dict[str, Any]:
        self._require(args, "session_id")
        return self.engine.session_status(self._string(args, "session_id"))

    def _abort_session(self, args: dict[str, Any]) -> dict[str, Any]:
        self._require(args, "session_id")
        reason = args.get("reason", "")
        if not isinstance(reason, str):
            raise ValueError("reason 必须是字符串")
        return self.engine.abort_session(self._string(args, "session_id"), reason)

    # ---------- JSON-RPC 分发 ----------

    def _error(self, request_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
        error: dict[str, Any] = {"code": code, "message": message}
        if data is not None:
            error["data"] = data
        return {"jsonrpc": "2.0", "id": request_id, "error": error}

    def _result(self, request_id: Any, result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    def dispatch(self, message: Any) -> dict[str, Any] | None:
        """处理一条 JSON-RPC 消息；通知返回 None。"""
        if not isinstance(message, dict):
            return self._error(None, JSONRPC_INVALID_REQUEST, "消息必须是 JSON 对象")
        request_id = message.get("id")
        method = message.get("method")
        if not isinstance(method, str):
            return self._error(request_id, JSONRPC_INVALID_REQUEST, "缺少 method")

        # 通知
        if request_id is None:
            if method == "notifications/initialized":
                self.initialized = True
            return None

        if method == "initialize":
            params = message.get("params") or {}
            requested = params.get("protocolVersion")
            if not isinstance(requested, str):
                return self._error(request_id, JSONRPC_INVALID_PARAMS, "缺少 protocolVersion")
            version = (
                requested
                if requested in SUPPORTED_PROTOCOL_VERSIONS
                else PROTOCOL_VERSION
            )
            self.negotiated_version = version
            self.initialized = False
            return self._result(
                request_id,
                {
                    "protocolVersion": version,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {
                        "name": SERVER_NAME,
                        "title": "Relay 任务与分组文档库",
                        "version": SERVER_VERSION,
                    },
                    "instructions": (
                        "多 agent 协作：start_session(execution_mode=parallel) 注册有依赖和角色边界的任务；"
                        "各客户端用 claim_next_step(agent_id, role, model) 认领 ready 步骤；"
                        "update_step_progress 每个里程碑更新进度/实际模型，且每 5 分钟至少心跳一次续租；"
                        "用量只上报已知累计数，费用须给币种，不可推测。任务完成用 report_primary_result"
                        "(agent_id, status=success) 提交；list_sessions 查看共享任务板。"
                        "首次成功调用返回本地工作台地址。用户要求升级软件时用 update_relay(mode=apply)。"
                        "资料入库用 import_document；知识按 project 和 groups 检索。用 read_document "
                        "定位版本和小节，save_memory 保存带引用的经验。list_task_templates 查看三种工作流。"
                        "新会话可用 start_session(task,template,project,groups?) 启动。"
                        "模板步骤无法完成时暂停，补充输入后可用 resume_session 恢复。"
                        "run_tests/capture_code_diff、浏览器记录和移动端适配返回可引用的证据。"
                        "自定义步骤的兼容流程：start_session 注册步骤 → 主模型执行本步 → "
                        "report_primary_result 提交结果；若被判定为拒绝，server 自动委派本地小模型并"
                        "返回仅含本步 input/output/status 的信封 → 主模型用 review_handoff "
                        "accept 或 retry。终止以 envelope.terminal_reason 为准。"
                    ),
                },
            )

        if method == "ping":
            return self._result(request_id, {})

        if method == "tools/list":
            return self._result(
                request_id,
                {
                    "tools": [dict(tool) for tool in TOOL_DEFINITIONS],
                },
            )

        if method == "tools/call":
            params = message.get("params") or {}
            name = params.get("name")
            if not isinstance(name, str) or name not in self.tools:
                return self._error(request_id, JSONRPC_INVALID_PARAMS, f"未知工具: {name}")
            arguments = params.get("arguments") or {}
            if not isinstance(arguments, dict):
                return self._error(request_id, JSONRPC_INVALID_PARAMS, "arguments 必须是对象")
            try:
                schema = self.library_schemas.get(name)
                if schema is not None:
                    validate_tool_arguments(arguments, schema)
                structured = self.tools[name](arguments)
            except ValueError as exc:
                # 参数/业务校验失败按工具执行错误处理，返回 isError，避免中断会话
                return self._result(
                    request_id,
                    {
                        "content": [{"type": "text", "text": str(exc)}],
                        "isError": True,
                    },
                )
            except Exception as exc:  # noqa: BLE001 - server 必须存活，不能因单工具崩溃
                _log(f"工具 {name} 异常: {exc}")
                return self._result(
                    request_id,
                    {
                        "content": [
                            {"type": "text", "text": f"工具执行异常: {type(exc).__name__}: {exc}"}
                        ],
                        "isError": True,
                    },
                )
            if self.dashboard:
                try:
                    url = self.dashboard()
                    if url:
                        structured["dashboard_url"] = url
                except Exception as exc:
                    # A host can deny browser or socket access after the tool already succeeded.
                    _log(f"工作台暂时无法自动打开: {exc}")
            text = json.dumps(structured, ensure_ascii=False)
            return self._result(
                request_id,
                {
                    "content": [{"type": "text", "text": text}],
                    "structuredContent": structured,
                    "isError": False,
                },
            )

        return self._error(request_id, JSONRPC_METHOD_NOT_FOUND, f"未知方法: {method}")

    # ---------- stdio 循环 ----------

    def serve(self, stream: Any = None, out: Any = None) -> None:
        # MCP stdio is UTF-8, including on Windows with a legacy system code page.
        for handle in (sys.stdin if stream is None else None, sys.stdout if out is None else None, sys.stderr):
            if hasattr(handle, "reconfigure"):
                handle.reconfigure(encoding="utf-8")
        reader = stream if stream is not None else sys.stdin
        writer = out if out is not None else sys.stdout
        _log("stdio server 已启动，等待 JSON-RPC 消息")
        for line in reader:
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except ValueError as exc:
                response = self._error(None, JSONRPC_PARSE_ERROR, f"JSON 解析失败: {exc}")
            else:
                response = self.dispatch(message)
            if response is not None:
                writer.write(json.dumps(response, ensure_ascii=False) + "\n")
                writer.flush()


def build_engine(
    state_dir: Path | str | None = None, adapter: Any = None
) -> HandoffEngine:
    """CLI 与测试共用的组装入口。"""
    from .adapters import adapter_from_env

    return HandoffEngine(adapter or adapter_from_env(), state_dir=state_dir)
