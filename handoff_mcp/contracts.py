"""契约层：步骤边界、策略、工具 JSON Schema、回传信封。

本模块不依赖任何第三方库，既是运行时常量来源，也是对外发布接口契约的单一真源。
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_PROTOCOL_VERSIONS = (
    "2024-11-05",
    "2025-03-26",
    "2025-06-18",
    "2026-07-28",
)
SERVER_NAME = "relay-mcp"
SERVER_VERSION = "1.3.1"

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
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "minLength": 1, "description": "任务级只读描述。"},
                "steps": {"type": "array", "items": _STEP_SCHEMA, "minItems": 1},
                "policy": _POLICY_SCHEMA,
                "session_id": {"type": "string", "description": "可选，指定会话 id；缺省则生成。"},
                "execution_mode": {"type": "string", "enum": ["sequential", "parallel"], "default": "sequential"},
            },
            "required": ["task", "steps"],
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "policy": _POLICY_SCHEMA,
                "next_step": {"type": ["object", "null"]},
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
            "判定为 refused/inability 时自动把该步输入委派给本地备选小模型，并返回交接信封。"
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
                "state": {"type": "string", "enum": ["running", "completed", "failed", "aborted"]},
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


# ---------- 校验 ----------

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
