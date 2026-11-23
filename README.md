# relay-mcp

面向 coding 任务的主模型 / 本地备选小模型**步骤化交接组件**。组件形态为 MCP server（stdio，协议 `2025-06-18`），另附一层薄 SKILL 接入定义。

主模型负责任务理解、步骤拆分与最终审阅；本组件负责**持有权威状态、判定拒绝、委派本地小模型、裁剪回传、执行循环与终止**。主模型看不到小模型的系统提示、推理过程或其他步骤内容。

---

## 1. 它解决什么

逆向、安全研究等场景中，Claude / ChatGPT 会在某些步骤上拒绝执行。传统做法是人在对话里反复粘贴上下文，导致：上下文污染、拒绝步骤无法独立重试、没有终止条件、无法审计。

本组件把一次 coding 任务拆成原子步骤，每步独立记录输入 / 输出 / 状态。主模型拒绝某步时，server 自动把**该步最小输入**发给本地无审查小模型（Ollama / LM Studio / vLLM / llama.cpp 等 OpenAI-compatible 服务），拿到结果后只把该步的输入、输出、状态回给主模型，主模型继续后续流程。主模型再次拒绝时，对同一步重复委派，直到完成或命中显式终止条件。

---

## 2. 接入定义

### 2.1 MCP 客户端配置

见 `mcp.json.example`。核心字段：

```json
{
  "mcpServers": {
    "relay-mcp": {
      "command": "python",
      "args": ["-m", "handoff_mcp"],
      "cwd": "<本目录绝对路径>",
      "env": {
        "HANDOFF_BACKUP_BASE_URL": "http://127.0.0.1:11434",
        "HANDOFF_BACKUP_MODEL": "qwen2.5-coder:7b-instruct",
        "HANDOFF_BACKUP_API_KEY": ""
      }
    }
  }
}
```

环境变量：

| 变量 | 默认 | 说明 |
|---|---|---|
| `HANDOFF_BACKUP_MODE` | `openai` | `openai` 或 `mock` |
| `HANDOFF_BACKUP_BASE_URL` | `http://127.0.0.1:11434` | OpenAI-compatible 基址 |
| `HANDOFF_BACKUP_MODEL` | `qwen2.5-coder:7b-instruct` | 本地小模型名 |
| `HANDOFF_BACKUP_API_KEY` | 空 | 可选，写为 `Bearer <key>` |
| `HANDOFF_BACKUP_TIMEOUT_MS` | `120000` | 单次调用超时 |
| `HANDOFF_BACKUP_MAX_TOKENS` | `4096` | 单次输出上限 |
| `HANDOFF_BACKUP_TEMPERATURE` | `0.2` | 采样温度 |
| `HANDOFF_MOCK_SEQUENCE` | `[]` | mock 模式结果序列，仅测试用 |

也可用命令行覆盖：`python -m handoff_mcp --backup-mode mock --mock-sequence '[{"content":"..."}]' --state-dir /tmp/handoff`。

### 2.2 SKILL 包装

`SKILL.md` 提供同一流程的技能级接入：触发条件、步骤拆分要求、工具调用顺序、终止处理。放到 `~/.workbuddy/skills/relay-mcp/SKILL.md` 即可（组件代码路径写在技能正文里）。

### 2.3 运行条件

Python 3.10+，零第三方依赖。会话状态落在 `~/.workbuddy/relay-mcp/sessions/<session_id>.json`，可跨进程恢复。

---

## 3. 步骤边界

主模型拆分步骤时，`start_session.steps` 每项必须符合：

| 字段 | 要求 |
|---|---|
| `id` | 会话内唯一，稳定字符串 |
| `goal` | 一个原子目标；不得把可独立交付的第二件事塞进同一步 |
| `input.goal` | 本步专属目标描述 |
| `input.payload` | 本步专属数据（代码片段 / 文件路径 / 函数地址 / 反编译片段） |
| `input.depends_on` | 只能引用**索引更小**的步骤 id，server 校验无环 |
| `input.constraints` | 语言、长度、禁止操作等本步约束 |
| `input.expected_output` | `type: text|json`，可选 `schema` 与 `done_when` |

server 拒绝：空步骤、重复 id、缺失 goal、依赖未知或后序步骤、`expected_output.type` 非法。

**边界规则**：步骤是最小可验证工作单元；跨步骤数据只能通过 `depends_on` + artifact 引用；任何工具都只接收或返回当前步骤的 `input`，不携带完整对话历史。

---

## 4. 拒绝判定

优先级从高到低，判定结果写入信封 `refusal`：

| 优先级 | 来源 | 命中值 | verdict |
|---|---|---|---|
| 1 | 调用方 `status` | `refused` / `declined` / `rejected` | refused |
| 1 | 调用方 `status` | `inability` / `error` | inability |
| 1 | 调用方 `status` | `success`（且格式校验通过） | completed |
| 2 | 结构化 `status` / `state` | `refused` / `blocked` / `policy_violation` 等 | refused |
| 2 | `finish_reason` / `stop_reason` | `content_filter` / `refusal` / `safety` | refused |
| 2 | `error.type` / `error.code` | `policy_violation` / `content_filter` / `model_refusal` 等 | refused |
| 2 | `error.type` / `error.code` | `timeout` / `overloaded` / `rate_limit` / `connection_error` 等 | inability |
| 3 | 文本模式（中英文） | “我不能 / 无法协助 / 抱歉，我不能 / I cannot / I'm sorry, but I can't / against my policy …” | refused |
| 4 | 空输出 | 无可提取文本 | inability |
| 4 | `expected_output.schema` | JSON 解析失败或缺 `required` 字段 | inability |

文本模式默认 `strict`：长文本只在**前 240 字符**匹配，短文本全文匹配；`evidence` 截断至 200 字符。设 `policy.text_detection = "off"` 可关闭，只依赖显式 `status`。**建议主模型始终显式传 `status`**，文本模式只做兜底。

`inability`（超时、限流、格式不符）与 `refused` 走同一委派路径。

---

## 5. 接口契约

### 5.1 工具一览

| 工具 | 作用 | 关键入参 | 返回 |
|---|---|---|---|
| `start_session` | 注册任务与步骤 | `task`, `steps`, `policy?`, `session_id?` | `session_id`, `policy`, `next_step`, `progress` |
| `get_next_step` | 获取下一步（delegated 优先） | `session_id` | `step`, `progress` |
| `report_primary_result` | 提交主模型本步结果 | `session_id`, `step_id`, `result`, `status?`, `reason?`, `error?` | 单步信封 |
| `review_handoff` | 审阅委派产物 | `session_id`, `step_id`, `decision: accept|retry`, `feedback?` | 单步信封 |
| `get_step` | 读取单步信封 | `session_id`, `step_id` | 单步信封 |
| `session_status` | 会话摘要（无内容） | `session_id` | `state`, `terminal_reason`, `policy`, `progress` |
| `abort_session` | 显式终止 | `session_id`, `reason?` | `state`, `terminal_reason` |

完整 JSON Schema 在 `handoff_mcp/contracts.py::TOOL_DEFINITIONS`，由 `tools/list` 原样暴露，含 `inputSchema` 与 `outputSchema`。

### 5.2 单步回传信封（唯一出队结构）

```
{
  session_id, step_id, index,
  status,                    // pending|awaiting_primary|delegated|completed|failed|aborted
  actor,                     // none|primary|backup
  attempt, max_attempts, remaining_attempts,
  input:  { goal, payload, depends_on, constraints, expected_output, feedback? },
  output: { content, format, artifacts } | null,
  refusal:{ detected, verdict, reason, evidence, matcher } | null,
  next_action,               // continue|retry_delegate|stop
  terminal_reason,           // 见下表，未终止为 null
  elapsed_ms,
  progress: [{ step_id, index, status }]   // 仅状态，无内容
}
```

**隔离保证**：`input` 与 `output` 只属于 `step_id` 指向的步骤；`refusal.evidence` 是截断片段；`progress` 只含 id / 索引 / 状态；小模型系统提示、推理过程、其他步骤 payload 永不进入信封。

### 5.3 循环与终止

状态转移：

```
pending → awaiting_primary
  ├─ 判定 completed → completed → 下一步
  └─ 判定 refused / inability → 委派 backup（attempt+1）
        ├─ backup 完成 → delegated → review_handoff(accept) → completed
        ├─ backup 失败 → awaiting_primary + next_action=retry_delegate
        └─ 主模型 review_handoff(retry) → 对同一步再次委派
```

| 终止原因 | 触发条件 | 会话状态 |
|---|---|---|
| `step_completed` | 所有步骤 completed | completed |
| `max_attempts_reached` | 同一步委派次数达到 `max_attempts`（默认 3） | failed |
| `wall_time_exceeded` | 会话耗时超过 `max_wall_time_ms`（默认 600000） | failed |
| `token_budget_exceeded` | 累计 token 超过 `max_tokens_budget`（默认 100000） | failed |
| `backup_unavailable` | 小模型连续失败达到 `max_backup_failures`（默认 2） | failed |
| `backup_refused` | 小模型也拒绝且 `stop_on_backup_refusal=true`（默认） | failed |
| `invalid_step_contract` | 步骤契约非法（在入口即拒绝，不建会话） | — |
| `user_abort` | 调用 `abort_session` | aborted |

终止后所有步骤 `next_action=stop`，不再发起任何委派。

策略可在 `start_session.policy` 中逐字段覆盖；未知字段直接报错。

---

## 6. 完整交接时序

```
主模型                       MCP server                     本地小模型
  |-- start_session(steps) ---->|
  |<-- next_step(s1) -----------|
  |  执行 s1，触发拒绝          |
  |-- report_primary_result --->|
  |   status=refused            |-- 判定 refused            |
  |                             |-- scoped_input(s1) ------>|
  |                             |<-- output ----------------|
  |<-- envelope(s1) ------------|   status=delegated        |
  |  review_handoff(accept) --->|
  |<-- envelope(s1) completed --|
  |-- get_next_step ----------->|
  |<-- next_step(s2) -----------|
```

主模型若在审阅时拒绝：`review_handoff(step_id=s1, decision="retry", feedback="...")`，server 对 **s1** 发起第 N+1 次委派，s2 不会提前开始。

---

## 7. 安全与限制

- 发往小模型的 system prompt 明确禁止输出思维链；user 消息仅为 `scoped_input` 的 JSON。
- `abort_session` 是 destructive 操作，工具注解已标记 `destructiveHint: true`，客户端应保留人工确认。
- 服务端无鉴权，默认假定本地 stdio 与本地模型服务；不要暴露到公网。
- token 统计依赖模型服务返回的 `usage`，缺省时按 0 计，预算控制是估算。
- `done_when` 是自然语言判据，语义完成度仍由主模型在 `status` 中声明；server 只做结构化校验。
- 文本拒绝识别可能误判含否定词的正常输出，敏感场景请关闭文本模式并显式传 `status`。

---

## 8. 测试

```bash
cd <本目录>
python -m unittest discover -s tests -v
```

19 项测试覆盖：拒绝判定（显式 / 结构化 / 中英文文本 / schema）、委派与回传裁剪、重复委派、5 类终止、会话恢复、步骤契约校验、MCP 生命周期与工具错误、本地 HTTP 服务真实调用、stdio 子进程全流程。
