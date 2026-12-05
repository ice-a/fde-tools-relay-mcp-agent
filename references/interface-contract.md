# 接口契约

MCP server 遵循 `2025-06-18`，stdio transport。`tools/list` 原样暴露 `handoff_mcp/contracts.py::TOOL_DEFINITIONS` 中的 `inputSchema` 与 `outputSchema`，该文件是契约的唯一真源。

## 步骤边界

多客户端并行能力见 [collaboration-api.md](collaboration-api.md)。`start_session.execution_mode` 默认 `sequential`；设 `parallel` 后不自动启动首步，所有 worker 改用 `claim_next_step`。可选步骤字段 `role` / `owner` / `model` 指定执行边界；`input.constraints.write_paths` 声明绝对写入范围。已认领任务后续写操作须带 `agent_id` 和本次 `claim_token`。

`start_session.steps` 每项必须满足：

| 字段 | 要求 |
|---|---|
| `id` | 会话内唯一，稳定字符串 |
| `goal` | 一个原子目标；不得把可独立交付的第二件事塞进同一步 |
| `input.goal` | 本步专属目标描述 |
| `input.payload` | 本步专属数据（代码片段 / 文件路径 / 函数地址 / 反编译片段） |
| `input.depends_on` | 只能引用**索引更小**的步骤 id，server 校验无环 |
| `input.constraints` | 语言、长度、禁止操作等本步约束 |
| `input.expected_output` | `type: text|json`，可选 `schema` 与 `done_when` |

入口拒绝：空步骤、重复 id、缺失 goal、依赖未知或后序步骤、`expected_output.type` 非法。

步骤是最小可验证工作单元；跨步骤数据只能通过 `depends_on` + artifact 引用；任何工具都只接收或返回当前步骤的 `input`，不携带完整对话历史。

## 任务、交接与软件更新

| 工具 | 作用 | 关键入参 | 返回 |
|---|---|---|---|
| `start_session` | 注册任务，或展开领域模板 | `task`，`steps` 或 `template`，`project?`、`groups?`、`context?`、`policy?`、`session_id?` | `session_id`、`policy`、`next_step`、`progress`，已绑定时含 `knowledge` |
| `get_next_step` | 获取下一步（delegated 优先） | `session_id` | `step`, `progress` |
| `report_primary_result` | 提交主模型本步结果 | `session_id`, `step_id`, `result`, `status?`, `reason?`, `error?` | 单步信封 |
| `delegate_step` | **主动委派**当前步骤，无需先尝试/拒绝 | `session_id`, `step_id`, `reason?`, `feedback?` | 单步信封 |
| `review_handoff` | 审阅委派产物（含主动委派） | `session_id`, `step_id`, `decision: accept|retry`, `feedback?` | 单步信封 |
| `get_step` | 读取单步信封 | `session_id`, `step_id` | 单步信封 |
| `session_status` | 会话摘要（无内容） | `session_id` | `state`, `terminal_reason`, `policy`, `progress` |
| `abort_session` | 显式终止 | `session_id`, `reason?` | `state`, `terminal_reason` |
| `claim_next_step` | 原子领取依赖满足且边界匹配的并行步骤 | `session_id`, `agent_id`, `role?`, `model?`, `lease_seconds?` | `step`, `progress`, `session_id` |
| `update_step_progress` | 续租，更新当前动作、模型与累计用量 | `session_id`, `step_id`, `agent_id`, `claim_token`, `progress_percent?`, `message?`, `model?`, token / cost 字段 | 单步信封 |
| `list_sessions` | 读取本机任务板状态 | 无 | `sessions`, `unreadable_sessions`, `generated_at` |
| `update_relay` | 检查或升级共享安装 | `mode: check（默认）或 apply` | `status`, `installed_version`, `available_version`, `restart_required` |

成功调用工具可附带 `dashboard_url`，指向当前状态目录的本地工作台。客户端在关闭自动启动或服务启动失败时仍可正常处理原工具结果。软件更新仅用于统一安装器管理的副本，从官方 GitHub main 获取源码，任务更新继续使用 `update_step_progress`。

## 文档库与模板工具

| 工具 | 操作 |
| --- | --- |
| `create_knowledge_group`、`list_knowledge_groups` | 预建分组并枚举各组文档和记忆数量 |
| `import_document`、`read_document` | 导入单篇链接或 Markdown，按文档 ID、版本和小节阅读 |
| `search_knowledge` | 在同一项目的一组或多组中查找文档和记忆，按 `limit`、`offset` 分页，返回版本引用、片段和 `next_offset` |
| `save_memory`、`read_memory` | 新建、修订、归档记忆，保留指定版本的出处和验证证据 |
| `list_task_templates` | 查看研发、Web、移动端模板的可选输入和验收步骤 |

`start_session` 的 `steps` 与 `template` 必须二选一。模板会话需要 `project`，`groups` 默认使用模板分组，`context` 用于填写模板上下文。自定义步骤通过 `input.payload` 传上下文，绑定知识组时同时提供 `project` 和 `groups`。跨项目公共组通过 `public_groups=[{"project":"公共","group":"软件开发"}]` 显式选择。带绑定的步骤信封及 `session_status` 会返回 `knowledge`。模板遇到无法完成的步骤时进入 `paused`，`terminal_reason` 为空，`pause_reason` 保留原因。[使用示例](knowledge-library.md)

模板与并行会话的 `max_wall_time_ms` 默认值为 14400000，即 4 小时。自定义顺序会话默认值为 600000，即 10 分钟。显式传入的 `policy.max_wall_time_ms` 优先。

`pause_session(session_id, reason?)` 撤销未完成步骤的认领。`resume_session(session_id, inputs?, policy?)` 将按步骤 ID 给出的 `inputs` 对象合并到对应 `payload`，保留完成产物及历史，暂停时间从总时限中扣除。已耗尽的预算需要显式增加。并行步骤重新认领，顺序步骤在恢复信封或 `get_next_step` 中取得新 `claim_token`，旧凭证提交会被拒绝。`get_step.history` 可查看暂停、恢复、认领和过期记录。

新增管理接口包括 `update_document`、`rename_knowledge_group`、`set_group_visibility`、`merge_memories`、`review_memory_conflict`、`library_review_queue`、`backup_library`、`restore_library`、`export_group` 和 `set_search_aliases`。合并与冲突复核的 `expected_versions` 为与 `memory_ids` 逐项对应的整数数组。修订使用预期版本防止并发覆盖。[知识库管理](knowledge-library.md)

导入接口包括 `start_import`、`retry_import`、`read_import_job`、`list_import_jobs`、`refresh_document` 和 `import_capabilities`。开发和分析产物统一返回 `relay:evidence:<32位ID>`，可由 `read_evidence` 读取和校验，也可加入记忆 `evidence`。[执行接口与参数](execution-tools.md)

文档和记忆返回 `created_at`，表示此版本保存时的 UTC 时间，以及完整 Markdown 正文的 `sha256`。按小节阅读时，哈希仍对应整篇正文。文档还返回稳定来源标识 `source_key`，有来源链接时包含 `source_url`。`list_knowledge_groups` 返回的 `document_count` 和 `memory_count` 按条目计数，每条资料的多个版本计为一条，记忆数量包含草稿、归档和待复核条目。

## 单步回传信封（唯一出队结构）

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
  terminal_reason,           // 未终止为 null
  elapsed_ms,
  role, owner, model, claim_token, lease_expires_at,
  progress_percent, progress_message, updated_at, usage,
  progress: [{ step_id, index, status, role, owner, model,
              progress_percent, progress_message, updated_at, usage }]
}
```

隔离保证：`input` 与 `output` 只属于 `step_id` 指向的步骤；`refusal.evidence` 是截断片段；`progress` 含 id / 索引 / 状态及角色、负责人和遥测，不含其他步骤 payload、结果正文和 claim_token。message 由调用方脱敏；小模型系统提示、推理过程不进入信封。

## 完整交接时序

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

主动委派路径（用户或技能明确要求本地模型接手）：

```
start_session → delegate_step(s1, reason="用户指定本地模型")
             → 信封 status=delegated, refusal=null, input.feedback 记录原因
             → review_handoff(accept|retry)
```

主动委派跳过主模型尝试与拒绝判定，但仍计入 `attempt`、受 `max_attempts` 约束，且必须通过 `review_handoff` 审阅。`reason` 与 `feedback` 合并写入本步 `input.feedback`，便于主模型核对委派依据。
