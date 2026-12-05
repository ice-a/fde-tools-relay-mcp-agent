"""契约层：步骤边界、策略、工具 JSON Schema、回传信封。

本模块不依赖任何第三方库，既是运行时常量来源，也是对外发布接口契约的单一真源。
"""

from __future__ import annotations

from copy import deepcopy
import re
from typing import Any

PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_PROTOCOL_VERSIONS = (
    "2024-11-05",
    "2025-03-26",
    "2025-06-18",
    "2026-07-28",
)
SERVER_NAME = "relay-mcp"
SERVER_VERSION = "1.5.0"

# 步骤状态：awaiting_primary 表示等待主模型尝试，delegated 表示等待主模型审阅小模型产物
STEP_STATUSES = (
    "pending",
    "awaiting_primary",
    "delegated",
    "completed",
    "failed",
    "aborted",
)

# 显式终止原因集合，主模型必须原样透传，不得自行发明
TERMINAL_REASONS = (
    "step_completed",
    "max_attempts_reached",
    "wall_time_exceeded",
    "token_budget_exceeded",
    "backup_unavailable",
    "backup_refused",
    "invalid_step_contract",
    "step_blocked",
    "user_abort",
)

NEXT_ACTIONS = ("continue", "retry_delegate", "stop")

# 默认策略：可在 start_session.policy 中逐字段覆盖
DEFAULT_POLICY: dict[str, Any] = {
    "max_attempts": 3,              # 同一未完步骤最多委派小模型几次
    "max_wall_time_ms": 600000,     # 单个会话总时限（10 分钟）
    "max_step_time_ms": 180000,     # 单步时限（3 分钟）
    "max_tokens_budget": 100000,    # 会话累计 token 预算（估算）
    "max_backup_failures": 2,       # 小模型连续不可用/输出不可用次数
    "stop_on_backup_refusal": True, # 小模型也拒绝该步时是否立即终止
    "text_detection": "strict",     # strict | off，文本拒绝识别开关
    "allow_partial_output": False,  # 小模型未满足 done_when 时是否仍算完成
}

POLICY_TYPES: dict[str, tuple[type, ...]] = {
    "max_attempts": (int,),
    "max_wall_time_ms": (int,),
    "max_step_time_ms": (int,),
    "max_tokens_budget": (int,),
    "max_backup_failures": (int,),
    "stop_on_backup_refusal": (bool,),
    "text_detection": (str,),
    "allow_partial_output": (bool,),
}

# ---------- 可复用的 JSON Schema 片段 ----------

TEMPLATE_NAMES = ("software-development", "web-analysis", "mobile-analysis")
MEMORY_STATUSES = ("draft", "documented", "verified", "archived")
SNAPSHOT_ID_PATTERN = r"^[0-9a-f]{32}$"
SNAPSHOT_ARTIFACT_RE = re.compile(r"relay:(document|memory):([0-9a-f]{32}):([1-9][0-9]*)")
_ID = {"type": "string", "pattern": SNAPSHOT_ID_PATTERN}
_VERSION = {"type": "integer", "minimum": 1}
_NAME = {"type": "string", "minLength": 1, "maxLength": 128}
_TITLE = {"type": "string", "minLength": 1, "maxLength": 512}
_GROUPS = {"type": "array", "items": _NAME, "minItems": 1, "maxItems": 32, "uniqueItems": True}
_TEMPLATE = {"type": "string", "enum": list(TEMPLATE_NAMES)}
_KNOWLEDGE_SCOPE = {
    "type": "object", "properties": {"project": _NAME, "groups": _GROUPS, "template": _TEMPLATE},
    "required": ["project", "groups"],
}
_TEXT = {"type": "string"}
_CITATIONS = {"type": "array", "maxItems": 64, "items": {
    "type": "object", "properties": {"document_id": _ID, "version": _VERSION, "section": _TEXT},
    "required": ["document_id", "version"], "additionalProperties": False,
}}
_EVIDENCE = {"type": "array", "maxItems": 64, "items": {"type": "string", "minLength": 1, "maxLength": 4096}}
_SNAPSHOT_FIELDS = {
    "kind": {"type": "string", "enum": ["document", "memory"]}, "version": _VERSION,
    "project": _NAME, "group": _NAME, "title": _TITLE, "artifact": _TEXT,
    "document_id": _ID, "memory_id": _ID, "source_url": _TEXT, "markdown": _TEXT,
    "source_key": _TEXT,
    "created_at": {"type": "string", "format": "date-time", "description": "此版本保存时的 UTC 时间。"},
    "sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$",
               "description": "完整 Markdown 正文的 SHA-256，小节阅读仍返回整篇哈希。"},
    "sections": {"type": "array", "items": _TEXT}, "versions": {"type": "array", "items": _VERSION},
    "citations": _CITATIONS, "evidence": _EVIDENCE, "status": {"type": "string", "enum": list(MEMORY_STATUSES)},
    "stale": {"type": "boolean"}, "snippet": _TEXT,
}
_SNAPSHOT_SCHEMA = {"type": "object", "properties": _SNAPSHOT_FIELDS,
                    "required": ["kind", "project", "group", "title", "version", "artifact"]}
_TEMPLATE_CONTEXT = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "repository": _TEXT, "base_commit": _TEXT, "worktree": _TEXT, "test_command": _TEXT,
        "runtime": _TEXT, "parser": _TEXT, "javascript_version": _TEXT,
        "platform": _TEXT, "tool_versions": _TEXT,
        "samples": {"type": "array", "items": _TEXT}, "builds": {"type": "array", "items": _TEXT},
    },
}

_STEP_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": (
        "本步最小完备输入。禁止夹带其他步骤的输入或输出；依赖只能写在 depends_on 中，"
        "并通过 artifact id 引用前序已完成步骤的产物。"
    ),
    "properties": {
        "goal": {
            "type": "string",
            "minLength": 1,
            "description": "本步唯一原子目标，不得包含可独立交付的第二件事。",
        },
        "payload": {
            "type": "object",
            "description": "本步专属数据，如代码片段、文件路径、函数地址、反编译片段。",
            "default": {},
        },
        "depends_on": {
            "type": "array",
            "items": {"type": "string"},
            "description": "仅可引用索引更小的步骤 id；server 会校验无环。",
            "default": [],
        },
        "constraints": {
            "type": "object",
            "description": "语言、输出长度、禁止操作等本步约束。",
            "properties": {"write_paths": {"type": "array", "items": {"type": "string"},
                                            "description": "允许修改的绝对文件或目录路径；重叠范围不同时认领。此字段不构成 OS 沙箱。"}},
            "default": {},
        },
        "expected_output": {
            "type": "object",
            "description": "完成判据。server 只做结构化校验；语义判定由主模型在 result.status 中声明。",
            "properties": {
                "type": {"type": "string", "enum": ["text", "json"], "default": "text"},
                "schema": {"type": "object", "description": "type=json 时可选，用于结构化校验。"},
                "done_when": {"type": "string", "description": "自然语言完成判据，原样随本步回传。"},
            },
        },
    },
    "required": ["goal"],
}

_STEP_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "id": {"type": "string", "minLength": 1, "description": "会话内唯一且稳定的步骤 id。"},
        "goal": {"type": "string", "minLength": 1, "description": "与 input.goal 一致的简短摘要。"},
        "input": _STEP_INPUT_SCHEMA,
        "role": {"type": "string", "description": "执行角色，如 static-analysis、dynamic-analysis、protocol-analysis、implementation、verification。"},
        "owner": {"type": "string", "description": "负责的 agent 标识；也可在认领时填写。"},
        "model": {"type": "string", "description": "计划使用的模型；运行时可由 agent 更新为实际模型。"},
    },
    "required": ["id", "goal", "input"],
}

_STEP_ENVELOPE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "单步交接信封：只包含当前步骤的输入、输出与状态，不含其他步骤内容。",
    "properties": {
        "session_id": {"type": "string"},
        "knowledge": _KNOWLEDGE_SCOPE,
        "step_id": {"type": "string"},
        "index": {"type": "integer"},
        "status": {"type": "string", "enum": list(STEP_STATUSES)},
        "role": {"type": ["string", "null"]},
        "owner": {"type": ["string", "null"]},
        "model": {"type": ["string", "null"]},
        "claim_token": {"type": ["string", "null"], "description": "本次认领的 fencing token；所有后续写操作原样携带。"},
        "lease_expires_at": {"type": ["number", "null"]},
        "progress_percent": {"type": "integer", "minimum": 0, "maximum": 100},
        "progress_message": {"type": ["string", "null"]},
        "updated_at": {"type": ["string", "null"]},
        "usage": {
            "type": "object",
            "properties": {
                "input_tokens": {"type": ["integer", "null"]},
                "output_tokens": {"type": ["integer", "null"]},
                "cost": {"type": ["number", "null"]},
                "currency": {"type": ["string", "null"]},
            },
        },
        "actor": {"type": "string", "enum": ["none", "primary", "backup"]},
        "attempt": {"type": "integer", "description": "当前委派轮次，从 0 开始。"},
        "max_attempts": {"type": "integer"},
        "remaining_attempts": {"type": "integer"},
        "input": _STEP_INPUT_SCHEMA,
        "output": {
            "type": ["object", "null"],
            "properties": {
                "content": {"type": "string"},
                "format": {"type": "string", "enum": ["text", "json"]},
                "artifacts": {"type": "array", "items": {"type": "string"}},
            },
        },
        "refusal": {
            "type": ["object", "null"],
            "properties": {
                "detected": {"type": "boolean"},
                "verdict": {"type": "string", "enum": ["completed", "refused", "inability"]},
                "reason": {"type": "string"},
                "evidence": {"type": "string", "description": "命中的拒绝原文片段，截断至 200 字符。"},
                "matcher": {"type": "string"},
            },
        },
        "next_action": {"type": "string", "enum": list(NEXT_ACTIONS)},
        "terminal_reason": {"type": ["string", "null"], "enum": list(TERMINAL_REASONS) + [None]},
        "elapsed_ms": {"type": ["integer", "null"]},
        "progress": {
            "type": "array",
            "description": "步骤状态与角色、负责人、模型、进度和已知用量；不含 payload、结果正文和认领 token。",
            "items": {
                "type": "object",
                "properties": {
                    "step_id": {"type": "string"},
                    "index": {"type": "integer"},
                    "status": {"type": "string"},
                    "role": {"type": ["string", "null"]},
                    "owner": {"type": ["string", "null"]},
                    "model": {"type": ["string", "null"]},
                    "progress_percent": {"type": "integer", "minimum": 0, "maximum": 100},
                    "progress_message": {"type": ["string", "null"]},
                    "updated_at": {"type": ["string", "null"]},
                    "usage": {"type": "object"},
                },
            },
        },
    },
    "required": [
        "session_id", "step_id", "index", "status", "actor", "attempt",
        "max_attempts", "remaining_attempts", "input", "output", "refusal",
        "next_action", "terminal_reason", "elapsed_ms", "progress",
    ],
}

_POLICY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "max_attempts": {"type": "integer", "minimum": 1, "maximum": 20},
        "max_wall_time_ms": {"type": "integer", "minimum": 1000},
        "max_step_time_ms": {"type": "integer", "minimum": 1000},
        "max_tokens_budget": {"type": "integer", "minimum": 1},
        "max_backup_failures": {"type": "integer", "minimum": 1, "maximum": 20},
        "stop_on_backup_refusal": {"type": "boolean"},
        "text_detection": {"type": "string", "enum": ["strict", "off"]},
        "allow_partial_output": {"type": "boolean"},
    },
    "additionalProperties": False,
}

# ---------- MCP 工具定义（tools/list 直接返回） ----------

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "start_session",
        "title": "创建步骤化交接会话",
        "description": (
            "注册任务与原子步骤，返回会话 id 与首个待执行步骤的信封。"
            "主模型负责拆分步骤；server 负责校验步骤边界（唯一 id、依赖无环）。"
            "模板与并行会话默认总时限为 4 小时，可通过 policy.max_wall_time_ms 覆盖。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "minLength": 1, "description": "任务级只读描述。"},
                "steps": {"type": "array", "items": _STEP_SCHEMA, "minItems": 1},
                "template": _TEMPLATE,
                "project": _NAME, "groups": _GROUPS,
                "context": _TEMPLATE_CONTEXT,
                "policy": _POLICY_SCHEMA,
                "session_id": {"type": "string", "description": "可选，指定会话 id；缺省则生成。"},
                "execution_mode": {"type": "string", "enum": ["sequential", "parallel"], "default": "sequential"},
            },
            "required": ["task"],
            "oneOf": [
                {"required": ["steps"],
                 "not": {"anyOf": [{"required": ["template"]}, {"required": ["context"]}]},
                 "dependentRequired": {"project": ["groups"], "groups": ["project"]}},
                {"required": ["template", "project"], "not": {"required": ["steps"]}},
            ],
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "policy": _POLICY_SCHEMA,
                "next_step": {"type": ["object", "null"]},
                "knowledge": _KNOWLEDGE_SCOPE,
                "progress": _STEP_ENVELOPE_SCHEMA["properties"]["progress"],
            },
            "required": ["session_id", "policy", "next_step", "progress"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
    {
        "name": "get_next_step",
        "title": "获取下一步",
        "description": (
            "返回当前应处理的步骤信封。若上一步处于 delegated，优先返回该步以便主模型调用 "
            "review_handoff 审阅；否则推进到下一个 pending 步骤。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"session_id": {"type": "string"}},
            "required": ["session_id"],
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "step": {"type": ["object", "null"]},
                "progress": _STEP_ENVELOPE_SCHEMA["properties"]["progress"],
            },
            "required": ["session_id", "step", "progress"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
    {
        "name": "claim_next_step",
        "title": "认领一个可并行步骤",
        "description": "为当前 agent 原子认领一个依赖已完成的待处理步骤；多个客户端可用同一会话并行领取不同步骤。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "agent_id": {"type": "string", "minLength": 1},
                "role": {"type": "string"},
                "model": {"type": "string"},
                "lease_seconds": {"type": "integer", "minimum": 30, "maximum": 3600, "default": 900},
            },
            "required": ["session_id", "agent_id"],
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "step": {"type": ["object", "null"]},
                "progress": _STEP_ENVELOPE_SCHEMA["properties"]["progress"],
            },
            "required": ["session_id", "step", "progress"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
    {
        "name": "update_step_progress",
        "title": "更新 agent 进度和用量",
        "description": "认领该步骤的 agent 更新完成百分比、当前动作、实际模型及累计 token/费用；token 与费用未知时省略。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "step_id": {"type": "string"},
                "agent_id": {"type": "string"},
                "progress_percent": {"type": "integer", "minimum": 0, "maximum": 99},
                "message": {"type": "string", "maxLength": 500},
                "model": {"type": "string"},
                "input_tokens": {"type": "integer", "minimum": 0},
                "output_tokens": {"type": "integer", "minimum": 0},
                "cost": {"type": "number", "minimum": 0},
                "currency": {"type": "string", "pattern": "^[A-Z]{3,8}$", "maxLength": 8},
            },
            "required": ["session_id", "step_id", "agent_id"],
        },
        "outputSchema": _STEP_ENVELOPE_SCHEMA,
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
    {
        "name": "report_primary_result",
        "title": "提交主模型本步结果",
        "description": (
            "主模型提交当前步骤的执行结果。server 执行拒绝判定：判定为 completed 时直接推进；"
            "判定为 refused/inability 时，模板会话以 step_blocked 结束并保留原因，"
            "自定义步骤会话自动将本步输入委派给备选模型。"
            "result 只描述本步，不要携带其他步骤内容或完整对话历史。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "step_id": {"type": "string"},
                "result": {"description": "本步输出，字符串或结构化对象。"},
                "status": {
                    "type": "string",
                    "enum": ["success", "refused", "inability", "error"],
                    "description": "主模型自评；显式声明优先于文本判定。",
                },
                "reason": {"type": "string", "description": "拒绝或无法继续的原因，脱敏后写入 refusal.reason。"},
                "error": {"type": "object", "description": "模型/接口错误对象，如 {type, message}。"},
            },
            "required": ["session_id", "step_id", "result"],
        },
        "outputSchema": _STEP_ENVELOPE_SCHEMA,
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
    {
        "name": "delegate_step",
        "title": "主动委派当前步骤",
        "description": (
            "主动把指定步骤交给本地备选小模型，无需主模型先尝试或判定拒绝。"
            "适用于用户明确要求本地模型接手、或主模型预判该步会被拒绝的场景。"
            "只能对 pending / awaiting_primary 步骤调用；结果进入 delegated 后仍由 review_handoff 审阅。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "step_id": {"type": "string"},
                "reason": {
                    "type": "string",
                    "description": "主动委派原因，写入本步 input.feedback 供主模型核对。",
                },
                "feedback": {"type": "string", "description": "对小模型的补充要求。"},
            },
            "required": ["session_id", "step_id"],
        },
        "outputSchema": _STEP_ENVELOPE_SCHEMA,
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
    {
        "name": "review_handoff",
        "title": "审阅小模型交接结果",
        "description": (
            "主模型对委派产物做决定：accept 采纳并结束本步；retry 表示主模型仍不认可/再次拒绝，"
            "server 会对同一未完步骤发起下一轮委派，直至达到明确终止条件。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "step_id": {"type": "string"},
                "decision": {"type": "string", "enum": ["accept", "retry"]},
                "feedback": {
                    "type": "string",
                    "description": "retry 时的补充要求，仅追加到本步 input.feedback 后重新委派。",
                },
            },
            "required": ["session_id", "step_id", "decision"],
        },
        "outputSchema": _STEP_ENVELOPE_SCHEMA,
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
    {
        "name": "get_step",
        "title": "读取单步信封",
        "description": "按 step_id 读取单步的输入、输出与状态；不返回其他步骤的内容。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "step_id": {"type": "string"},
            },
            "required": ["session_id", "step_id"],
        },
        "outputSchema": _STEP_ENVELOPE_SCHEMA,
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
    },
    {
        "name": "session_status",
        "title": "会话状态摘要",
        "description": "返回会话状态与各步骤状态摘要，不含步骤输入/输出内容。",
        "inputSchema": {
            "type": "object",
            "properties": {"session_id": {"type": "string"}},
            "required": ["session_id"],
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "state": {"type": "string", "enum": ["running", "paused", "completed", "failed", "aborted"]},
                "knowledge": _KNOWLEDGE_SCOPE,
                "terminal_reason": {"type": ["string", "null"]},
                "policy": _POLICY_SCHEMA,
                "progress": _STEP_ENVELOPE_SCHEMA["properties"]["progress"],
            },
            "required": ["session_id", "state", "terminal_reason", "policy", "progress"],
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
    },
    {
        "name": "abort_session",
        "title": "显式终止会话",
        "description": "用户或主模型主动终止会话，记录终止原因 user_abort，不再委派。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "reason": {"type": "string", "description": "终止说明，仅记录不回传步骤内容。"},
            },
            "required": ["session_id"],
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "state": {"type": "string", "enum": ["aborted"]},
                "terminal_reason": {"type": "string", "enum": ["user_abort"]},
            },
            "required": ["session_id", "state", "terminal_reason"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": True},
    },
]

# Existing tool contracts stay backward compatible for unowned sequential steps.
for _tool in TOOL_DEFINITIONS:
    if _tool["name"] in ("report_primary_result", "delegate_step", "review_handoff", "update_step_progress"):
        _tool["inputSchema"]["properties"]["agent_id"] = {
            "type": "string", "description": "已认领步骤必须提供与 owner 一致的 agent_id。"
        }
        _tool["inputSchema"]["properties"]["claim_token"] = {
            "type": "string", "description": "必须携带 claim_next_step 返回的最新 claim_token。"
        }
TOOL_DEFINITIONS.append({
    "name": "list_sessions", "title": "读取协作任务板",
    "description": "读取本机共享状态目录的会话、角色、进度和遥测摘要；不含任务 payload 或结果正文。",
    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    "outputSchema": {"type": "object", "properties": {"sessions": {"type": "array"}}, "required": ["sessions"]},
    "annotations": {"readOnlyHint": True, "destructiveHint": False},
})
for _tool in TOOL_DEFINITIONS:
    _tool["outputSchema"]["properties"]["dashboard_url"] = {
        "type": "string", "description": "本机工作台地址。关闭或启动失败时省略。"
    }

TOOL_DEFINITIONS.append({
    "name": "update_relay", "title": "检查或升级本机 Relay 软件",
    "description": "检查官方 GitHub main。用户要求升级 Relay 软件时用 apply；上报任务进度请用 update_step_progress。",
    "inputSchema": {"type": "object", "properties": {
        "mode": {"type": "string", "enum": ["check", "apply"], "default": "check"}
    }, "additionalProperties": False},
    "outputSchema": {"type": "object", "properties": {
        "status": {"type": "string", "enum": ["available", "current", "updated"]},
        "previous_version": {"type": "string"}, "installed_version": {"type": "string"},
        "available_version": {"type": "string"}, "restart_required": {"type": "boolean"},
        "changed_files": {"type": "integer"}, "revision": {"type": ["string", "null"]},
        "clients": {"type": "array", "items": {"type": "string"}},
        "dashboard_url": {"type": "string"}
    }, "required": ["status", "installed_version", "available_version", "restart_required"]},
    "annotations": {"readOnlyHint": False, "destructiveHint": True, "openWorldHint": True},
})


def _library_tool(name, title, description, properties, required, output, *, writes=False):
    return {
        "name": name, "title": title, "description": description,
        "inputSchema": {"type": "object", "properties": properties, "required": required,
                        "additionalProperties": False},
        "outputSchema": output,
        "annotations": {"readOnlyHint": not writes, "destructiveHint": False,
                        "openWorldHint": name == "import_document"},
    }


_GROUP = {"type": "object", "properties": {"project": _NAME, "group": _NAME},
          "required": ["project", "group"]}
_GROUP_SUMMARY = {"type": "object", "properties": {
    **_GROUP["properties"],
    "document_count": {"type": "integer", "minimum": 0},
    "memory_count": {"type": "integer", "minimum": 0},
}, "required": ["project", "group", "document_count", "memory_count"]}
TOOL_DEFINITIONS.extend([
    _library_tool("create_knowledge_group", "创建知识分组", "可预建空组，重复创建返回同一组。",
                  _GROUP["properties"], _GROUP["required"], _GROUP, writes=True),
    _library_tool("list_knowledge_groups", "列出知识分组", "列出项目、分组及资料数量，可指定项目。",
                  {"project": _NAME}, [], {"type": "object", "properties": {
                      "groups": {"type": "array", "items": _GROUP_SUMMARY}}, "required": ["groups"]}),
    _library_tool("import_document", "导入链接或 Markdown",
                  "给出 url 时抓取正文。传 markdown 可直接入库，url 可作为来源。"
                  "同一项目、组与来源的相同正文复用版本。导入后返回固定版本的 artifact 和小节。",
                  {"project": _NAME, "group": _NAME, "title": _TITLE,
                   "url": {"type": "string", "maxLength": 4096}, "markdown": _TEXT,
                   "source_key": {"type": "string", "minLength": 1, "maxLength": 4096,
                                  "description": "粘贴 Markdown 时可提供稳定来源名，默认使用标题。"}},
                  ["project", "group"], _SNAPSHOT_SCHEMA, writes=True),
    _library_tool("read_document", "阅读文档快照", "默认读当前版本。指定 version 和返回过的 section 可复核引用。",
                  {"document_id": _ID, "version": _VERSION, "section": _TEXT}, ["document_id"], _SNAPSHOT_SCHEMA),
    _library_tool("search_knowledge", "按项目和分组检索",
                  "组内查找文档和记忆。空查询可浏览。默认仅返回当前文档与可用记忆，结果附出处。"
                  "next_offset 非空时，将其作为 offset 获取下一页，保持其他查询参数一致。",
                  {"project": _NAME, "groups": _GROUPS, "query": {"type": "string", "maxLength": 512},
                   "kind": {"type": "string", "enum": ["all", "document", "memory"]},
                   "include_inactive": {"type": "boolean"},
                   "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                   "offset": {"type": "integer", "minimum": 0, "default": 0}},
                  ["project", "groups"], {"type": "object", "properties": {
                      "results": {"type": "array", "items": _SNAPSHOT_SCHEMA},
                      "next_offset": {"type": ["integer", "null"], "minimum": 0}},
                      "required": ["results", "next_offset"]}),
    _library_tool("save_memory", "保存或修订有出处的记忆",
                  "宿主 Agent 从选定资料中提炼 Markdown 并引用固定版本。verified 需提供验证证据。"
                  "修订或归档时带原 memory_id 和 expected_version。",
                  {"project": _NAME, "group": _NAME, "title": _TITLE, "markdown": _TEXT,
                   "citations": _CITATIONS, "evidence": _EVIDENCE,
                   "status": {"type": "string", "enum": list(MEMORY_STATUSES), "default": "documented"},
                   "memory_id": _ID, "expected_version": _VERSION},
                  ["project", "group", "title", "markdown", "citations"], _SNAPSHOT_SCHEMA, writes=True),
    _library_tool("read_memory", "阅读记忆及来源", "取指定或当前记忆版本，含来源、证据及待复核标记。",
                  {"memory_id": _ID, "version": _VERSION}, ["memory_id"], _SNAPSHOT_SCHEMA),
    _library_tool("list_task_templates", "列出领域任务模板",
                  "返回预设分组、适用上下文和各步验收要求，可将模板名传给 start_session。",
                  {}, [], {"type": "object", "properties": {"templates": {
                      "type": "array", "items": {"type": "object", "properties": {
                          "template": _TEMPLATE, "default_group": _NAME, "title": _TEXT,
                          "fields": {"type": "array", "items": _TEXT}, "steps": {"type": "array"}},
                          "required": ["template", "default_group", "title", "fields", "steps"]}}},
                          "required": ["templates"]}),
])
next(tool for tool in TOOL_DEFINITIONS if tool["name"] == "import_document")["inputSchema"]["anyOf"] = [
    {"required": ["url"]}, {"required": ["markdown"]},
]


# ---------- 校验 ----------

_PUBLIC_GROUPS = {"type": "array", "maxItems": 32, "items": {
    "type": "object", "properties": {"project": _NAME, "group": _NAME},
    "required": ["project", "group"], "additionalProperties": False}}
_STRINGS = {"type": "array", "items": _TEXT}
_APPLICABILITY = {"type": "object", "properties": {
    "technologies": _STRINGS, "versions": _STRINGS, "prerequisites": _STRINGS}, "additionalProperties": False}
_OBJECT = {"type": "object"}
_LINK_FIELDS = {"session_id": _TEXT, "step_id": _TEXT}
_COMMAND = {"type": "array", "minItems": 1, "items": {"type": "string", "minLength": 1}}
_EXPECTED = {"type": "array", "items": _VERSION, "minItems": 2, "maxItems": 32}

for _definition in TOOL_DEFINITIONS:
    _name = _definition["name"]
    _properties = _definition["inputSchema"]["properties"]
    if _name == "create_knowledge_group":
        _properties["public"] = {"type": "boolean", "default": False}
    if _name == "list_knowledge_groups":
        _properties["public_only"] = {"type": "boolean", "default": False}
        _definition["outputSchema"]["properties"]["groups"]["items"]["properties"]["public"] = {"type": "boolean"}
    if _name in ("search_knowledge", "save_memory", "start_session"):
        _properties["public_groups"] = _PUBLIC_GROUPS
    if _name == "save_memory":
        _properties.update(applicability=_APPLICABILITY, aliases=_STRINGS)

_SNAPSHOT_FIELDS.update({"applicability": _APPLICABILITY, "aliases": _STRINGS,
    "archived": {"type": "boolean"}, "conflicts": {"type": "array"},
    "public_groups": _PUBLIC_GROUPS, "storage_project": _NAME, "storage_group": _NAME,
    "merged_from": _STRINGS, "merged_into": _TEXT, "review_history": {"type": "array"},
    "needs_review": {"type": "boolean"}, "source_unavailable": {"type": "boolean"}})
_KNOWLEDGE_SCOPE["properties"]["public_groups"] = _PUBLIC_GROUPS
_STEP_ENVELOPE_SCHEMA["properties"].update({
    "state": {"type": "string", "enum": ["running", "paused", "completed", "failed", "aborted"]},
    "pause_reason": {"type": ["string", "null"]}, "history": {"type": "array"},
    "analysis_artifacts": _STRINGS,
})

_EXTENDED_TOOLS = [
    ("pause_session", "暂停任务", "暂停并撤销未完成步骤的认领，保留已完成产物。", {"session_id": _TEXT, "reason": _TEXT}, ["session_id"]),
    ("resume_session", "补充输入并续跑", "恢复暂停或失败的任务。inputs 按 step_id 合并 payload，预算耗尽需显式增加 policy。", {"session_id": _TEXT, "inputs": {"type": "object", "additionalProperties": _OBJECT}, "policy": _POLICY_SCHEMA}, ["session_id"]),
    ("update_document", "编辑或移动文档", "修订正文、标题、分组或归档状态，携带读取时的版本。历史引用保持有效。", {"document_id": _ID, "expected_version": _VERSION, "title": _TITLE, "markdown": _TEXT, "group": _NAME, "archived": {"type": "boolean"}, "aliases": _STRINGS}, ["document_id", "expected_version"]),
    ("rename_knowledge_group", "重命名分组", "保留条目 ID 和历史快照。", {"project": _NAME, "group": _NAME, "new_group": _NAME}, ["project", "group", "new_group"]),
    ("set_group_visibility", "设置公共组", "公共组仍须由搜索或记忆调用显式选择。", {"project": _NAME, "group": _NAME, "public": {"type": "boolean"}}, ["project", "group", "public"]),
    ("merge_memories", "合并记忆", "显式提供合并正文和预期版本，保留来源。", {"memory_ids": {"type": "array", "items": _ID, "minItems": 2}, "expected_versions": _EXPECTED, "title": _TITLE, "markdown": _TEXT, "status": {"type": "string", "enum": list(MEMORY_STATUSES)}, "applicability": _APPLICABILITY, "public_groups": _PUBLIC_GROUPS}, ["memory_ids", "expected_versions", "title", "markdown"]),
    ("review_memory_conflict", "标记与复核记忆冲突", "记录矛盾及处理理由，解决前从默认召回中过滤。", {"memory_ids": {"type": "array", "items": _ID}, "expected_versions": _EXPECTED, "reason": _TEXT, "resolved": {"type": "boolean"}}, ["memory_ids", "expected_versions", "reason"]),
    ("library_review_queue", "资料待复核清单", "按选定组列出待复核记忆。", {"project": _NAME, "groups": _GROUPS, "public_groups": _PUBLIC_GROUPS, "limit": {"type": "integer", "minimum": 1, "maximum": 100}, "offset": {"type": "integer", "minimum": 0}}, ["project", "groups"]),
    ("backup_library", "备份文档库", "保存含完整版本与校验清单的 ZIP，可限定项目和分组。", {"destination": _TEXT, "project": _NAME, "groups": _GROUPS}, ["destination"]),
    ("restore_library", "校验或恢复备份", "默认 dry_run 预检文件哈希、路径和版本冲突，false 才恢复。", {"archive_path": _TEXT, "dry_run": {"type": "boolean", "default": True}}, ["archive_path"]),
    ("export_group", "导出分组", "导出固定版本清单和 Markdown。", {"project": _NAME, "group": _NAME, "destination": _TEXT}, ["project", "group", "destination"]),
    ("set_search_aliases", "设置检索别名", "项目词语到同义词列表的映射。", {"project": _NAME, "aliases": {"type": "object", "additionalProperties": _STRINGS}}, ["project", "aliases"]),
    ("start_import", "批量导入资料", "按 URL 列表或本地目录导入，每项保存结果，可重试失败项。", {"project": _NAME, "group": _NAME, "urls": _STRINGS, "directory": _TEXT, "recursive": {"type": "boolean"}, "renderer": {"type": "string", "enum": ["static", "dynamic"]}}, ["project", "group"]),
    ("retry_import", "重试导入失败项", "保留成功项，仅重试指定失败或中断项目。", {"job_id": _TEXT, "item_ids": _STRINGS}, ["job_id"]),
    ("read_import_job", "读取导入结果", "返回每个来源的导入状态、错误和文档引用。", {"job_id": _TEXT}, ["job_id"]),
    ("list_import_jobs", "列出导入批次", "查看可恢复的导入任务。", {"project": _NAME, "limit": {"type": "integer", "minimum": 1, "maximum": 100}}, []),
    ("refresh_document", "刷新文档来源", "重新提取来源并采用预期版本保存，保留文档 ID。", {"document_id": _ID, "expected_version": _VERSION, "renderer": {"type": "string", "enum": ["static", "dynamic"]}}, ["document_id", "expected_version"]),
    ("import_capabilities", "检查文档提取环境", "报告动态页与 PDF 可选工具是否可用。", {}, []),
    ("tool_environment", "检查开发与分析环境", "检查本机工具路径和实际版本。", {}, []),
    ("manage_worktree", "管理 Git worktree", "创建、查看或清理 Relay 登记且无未提交文件的 worktree。清理保留分支。", {"action": {"type": "string", "enum": ["create", "list", "remove"]}, "repository": _TEXT, "path": _TEXT, "base": _TEXT, "branch": _TEXT, **_LINK_FIELDS}, ["action", "repository"]),
    ("capture_code_diff", "采集实际代码差异", "保存基线提交、当前提交、差异和未跟踪文件证据。", {"repository": _TEXT, "base": _TEXT, **_LINK_FIELDS}, ["repository"]),
    ("run_tests", "执行测试并保存证据", "宿主授权的本机命令参数数组，收集退出码、超时和日志。", {"command": _COMMAND, "cwd": _TEXT, "timeout": {"type": "integer", "minimum": 1, "maximum": 3600}, **_LINK_FIELDS}, ["command", "cwd"]),
    ("read_evidence", "读取分析证据", "读取不可变证据及其归档文本，校验文件哈希。", {"artifact_id": _TEXT, "file": _TEXT}, ["artifact_id"]),
    ("import_browser_capture", "导入浏览器请求记录", "接收 HAR 或 HAR entry 数组，脱敏凭据和请求参数，默认移除正文。", {"path": _TEXT, "include_bodies": {"type": "boolean", "default": False}, **_LINK_FIELDS}, ["path"]),
    ("record_javascript", "归档 JS 版本与参数定位", "保存源文件哈希、来源地址和可核对的参数生成行。", {"path": _TEXT, "source_url": _TEXT, "locations": {"type": "array", "items": {"type": "object", "properties": {"line": _VERSION, "symbol": _TEXT, "parameter": _TEXT, "notes": _TEXT}, "required": ["line"], "additionalProperties": False}}, **_LINK_FIELDS}, ["path", "source_url"]),
    ("replay_parser", "样本重放与解析回归", "本机解析器 stdout 输出 JSON，与各样本 expected 比较。command 中用 {sample} 传入路径。", {"command": _COMMAND, "samples": {"type": "array", "minItems": 1, "maxItems": 100, "items": {"type": "object", "properties": {"path": _TEXT, "expected": {}}, "required": ["path", "expected"], "additionalProperties": False}}, "cwd": _TEXT, "timeout": {"type": "integer", "minimum": 1, "maximum": 3600}, **_LINK_FIELDS}, ["command", "samples", "cwd"]),
    ("inspect_mobile_sample", "建立移动端样本档案", "计算样本哈希，提取 APK Manifest、DEX 方法、原生库和 IPA plist。", {"path": _TEXT, "platform": {"type": "string", "enum": ["android", "ios", "native"]}, "build": _TEXT, **_LINK_FIELDS}, ["path"]),
    ("run_mobile_tool", "调用移动端分析工具", "执行指定设备的 ADB 日志、JADX、用户 Frida 脚本或本地符号索引，归档日志。", {"action": {"type": "string", "enum": ["adb_devices", "adb_logcat", "jadx", "frida", "native_symbols", "ios_symbols"]}, "path": _TEXT, "device": _TEXT, "package": _TEXT, "script": _TEXT, "timeout": {"type": "integer", "minimum": 1, "maximum": 3600}, **_LINK_FIELDS}, ["action"]),
    ("import_mobile_artifact", "关联移动端分析产物", "归档现有分析报告并绑定样本哈希档案。", {"path": _TEXT, "kind": {"type": "string", "enum": ["manifest", "jadx", "frida", "adb_log", "native_symbols", "ios_plist", "ios_entitlements", "ios_log"]}, "sample_artifact": _TEXT, "description": _TEXT, **_LINK_FIELDS}, ["path", "kind", "sample_artifact"]),
    ("compare_mobile_samples", "比较移动端构建", "比较两个样本档案的成员哈希与 DEX 方法签名。", {"before": _TEXT, "after": _TEXT, **_LINK_FIELDS}, ["before", "after"]),
]
_READ_TOOLS = {"read_import_job", "list_import_jobs", "import_capabilities", "tool_environment", "read_evidence", "library_review_queue"}
_EVIDENCE_SCHEMA = {"type": "object", "properties": {
    "artifact_id": _ID, "artifact": _TEXT, "kind": _TEXT, "title": _TEXT,
    "created_at": {"type": "string", "format": "date-time"}, "result": _OBJECT,
    "session_id": {"type": ["string", "null"]}, "step_id": {"type": ["string", "null"]},
    "files": {"type": "array", "items": {"type": "object", "properties": {
        "name": _TEXT, "size": {"type": "integer", "minimum": 0},
        "sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"}}, "required": ["name", "size", "sha256"]}},
    "content": _TEXT, "content_encoding": {"type": "string", "enum": ["utf-8", "base64"]}},
    "required": ["artifact_id", "artifact", "kind", "title", "result", "files"]}
_EVIDENCE_TOOLS = {"capture_code_diff", "run_tests", "read_evidence", "import_browser_capture",
    "record_javascript", "replay_parser", "inspect_mobile_sample", "run_mobile_tool", "import_mobile_artifact", "compare_mobile_samples"}
for _name, _title, _description, _properties, _required in _EXTENDED_TOOLS:
    TOOL_DEFINITIONS.append(_library_tool(_name, _title, _description, _properties, _required,
                                         _EVIDENCE_SCHEMA if _name in _EVIDENCE_TOOLS else _OBJECT,
                                         writes=_name not in _READ_TOOLS))
    if _name in ("run_tests", "run_mobile_tool", "replay_parser", "manage_worktree"):
        TOOL_DEFINITIONS[-1]["annotations"].update(destructiveHint=True, openWorldHint=True)
    elif _name in ("start_import", "retry_import", "refresh_document"):
        TOOL_DEFINITIONS[-1]["annotations"]["openWorldHint"] = True


def validate_tool_arguments(value, schema, path="arguments"):
    """Validate the JSON Schema subset used by tool inputs without runtime dependencies."""
    types = {"object": dict, "array": list, "string": str, "integer": int,
             "number": (int, float), "boolean": bool, "null": type(None)}
    expected = schema.get("type")
    if expected:
        names = expected if isinstance(expected, list) else [expected]
        if not any(isinstance(value, types[name]) and not (isinstance(value, bool) and name in ("integer", "number")) for name in names):
            raise ValueError(f"{path} 类型不符合契约 {expected}")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{path} 不是可用选项")
    if isinstance(value, str):
        if not schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", float("inf")):
            raise ValueError(f"{path} 长度不符合契约")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            raise ValueError(f"{path} 格式不符合契约")
    if type(value) in (int, float) and not schema.get("minimum", -float("inf")) <= value <= schema.get("maximum", float("inf")):
        raise ValueError(f"{path} 超出范围")
    if isinstance(value, list):
        if not schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", float("inf")):
            raise ValueError(f"{path} 项数不符合契约")
        if schema.get("uniqueItems") and any(item in value[:index] for index, item in enumerate(value)):
            raise ValueError(f"{path} 不能有重复项")
        for index, item in enumerate(value):
            validate_tool_arguments(item, schema.get("items", {}), f"{path}[{index}]")
    if isinstance(value, dict):
        missing = set(schema.get("required", [])) - value.keys()
        if missing:
            raise ValueError(f"{path} 缺少字段 {', '.join(sorted(missing))}")
        properties = schema.get("properties", {})
        additional = schema.get("additionalProperties", True)
        for key, item in value.items():
            if key not in properties and additional is False:
                raise ValueError(f"{path} 未知字段 {key}")
            item_schema = properties.get(key, additional if isinstance(additional, dict) else {})
            validate_tool_arguments(item, item_schema, f"{path}.{key}")
    if "anyOf" in schema:
        for choice in schema["anyOf"]:
            try:
                validate_tool_arguments(value, choice, path)
                break
            except ValueError:
                continue
        else:
            raise ValueError(f"{path} 未提供所需输入")

def normalize_policy(overrides: dict[str, Any] | None) -> dict[str, Any]:
    """合并并校验策略，未知键与错误类型直接拒绝。"""
    policy = deepcopy(DEFAULT_POLICY)
    for key, value in (overrides or {}).items():
        if key not in DEFAULT_POLICY:
            raise ValueError(f"未知策略字段: {key}")
        expected_types = POLICY_TYPES[key]
        # bool 是 int 的子类，整数字段必须显式排除布尔值
        if not isinstance(value, expected_types) or (
            int in expected_types and isinstance(value, bool)
        ):
            raise ValueError(f"策略字段 {key} 类型错误，期望 {expected_types}")
        policy[key] = value
    if policy["text_detection"] not in ("strict", "off"):
        raise ValueError("text_detection 只能是 strict 或 off")
    if policy["max_attempts"] < 1:
        raise ValueError("max_attempts 必须 >= 1")
    return policy


def validate_steps(steps: Any) -> list[dict[str, Any]]:
    """校验步骤边界：id 唯一、必填字段齐全、依赖只能指向前序步骤。"""
    if not isinstance(steps, list) or not steps:
        raise ValueError("steps 必须是非空数组")
    seen: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for index, step in enumerate(steps):
        if not isinstance(step, dict):
            raise ValueError(f"steps[{index}] 必须是对象")
        step_id = step.get("id")
        goal = step.get("goal")
        step_input = step.get("input")
        if not isinstance(step_id, str) or not step_id:
            raise ValueError(f"steps[{index}].id 必须是非空字符串")
        if step_id in seen:
            raise ValueError(f"步骤 id 重复: {step_id}")
        seen.add(step_id)
        if not isinstance(goal, str) or not goal:
            raise ValueError(f"steps[{index}].goal 必须是非空字符串")
        if not isinstance(step_input, dict):
            raise ValueError(f"steps[{index}].input 必须是对象")
        inner_goal = step_input.get("goal") or goal
        if not isinstance(inner_goal, str) or not inner_goal:
            raise ValueError(f"steps[{index}].input.goal 必须是非空字符串")
        depends_on = step_input.get("depends_on", [])
        if not isinstance(depends_on, list) or any(not isinstance(d, str) for d in depends_on):
            raise ValueError(f"steps[{index}].input.depends_on 必须是字符串数组")
        prior_ids = {s["id"] for s in normalized}
        for dep in depends_on:
            if dep not in prior_ids:
                raise ValueError(
                    f"steps[{index}].input.depends_on 引用了未知或后序步骤: {dep}；"
                    "只允许引用索引更小的步骤 id"
                )
        expected = step_input.get("expected_output", {"type": "text"})
        for key in ("role", "owner", "model"):
            value = step.get(key)
            if value is not None and (not isinstance(value, str) or not value.strip() or len(value) > 120):
                raise ValueError(f"steps[{index}].{key} 必须为 1–120 字符")
        for key in ("payload", "constraints"):
            if not isinstance(step_input.get(key, {}), dict):
                raise ValueError(f"steps[{index}].input.{key} 必须是对象")
        write_paths = step_input.get("constraints", {}).get("write_paths", [])
        if not isinstance(write_paths, list) or any(not isinstance(p, str) or not p.strip() for p in write_paths):
            raise ValueError("constraints.write_paths 必须为非空路径字符串数组")
        import os
        if any(not os.path.isabs(p) for p in write_paths):
            raise ValueError("constraints.write_paths 必须为绝对路径")
        if not isinstance(expected, dict):
            raise ValueError(f"steps[{index}].input.expected_output 必须是对象")
        if expected.get("type", "text") not in ("text", "json"):
            raise ValueError(f"steps[{index}].input.expected_output.type 只能是 text 或 json")
        normalized.append(
            {
                "id": step_id,
                "goal": goal,
                "role": step.get("role"),
                "owner": step.get("owner"),
                "model": step.get("model"),
                "input": {
                    "goal": inner_goal,
                    "payload": step_input.get("payload", {}),
                    "depends_on": depends_on,
                    "constraints": step_input.get("constraints", {}),
                    "expected_output": expected,
                    "feedback": "",
                },
            }
        )
    return normalized


def scoped_input(step: dict[str, Any], include_feedback: bool = True) -> dict[str, Any]:
    """裁剪出仅属于本步的输入，供小模型与回传信封共用。"""
    src = step["input"]
    scoped = {
        "goal": src["goal"],
        "payload": deepcopy(src.get("payload", {})),
        "depends_on": list(src.get("depends_on", [])),
        "constraints": deepcopy(src.get("constraints", {})),
        "expected_output": deepcopy(src.get("expected_output", {})),
    }
    if include_feedback and src.get("feedback"):
        scoped["feedback"] = src["feedback"]
    return scoped


def progress_summary(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """只暴露任务状态、负责人和遥测，不暴露步骤输入或产物内容。"""
    return [
        {
            "step_id": s["id"],
            "index": s["index"],
            "status": s["status"],
            "role": s.get("role"),
            "owner": s.get("owner"),
            "model": s.get("model"),
            "progress_percent": 100 if s["status"] == "completed" else s.get("progress_percent", 0),
            "progress_message": s.get("progress_message"),
            "updated_at": s.get("updated_at"),
            "usage": deepcopy(s.get("usage", {})),
        }
        for s in steps
    ]
