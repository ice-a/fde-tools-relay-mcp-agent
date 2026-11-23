# relay-mcp

面向 coding 任务的**主模型 / 本地备选小模型步骤化交接**组件。以 MCP stdio server 实现（协议 `2025-06-18`），同时按 Skill 包组织：**一次安装到用户级 skills 目录，所有项目与技能共享同一份 MCP 配置**。

主模型负责步骤拆分与最终审阅；server 持有权威状态、判定拒绝、委派本地小模型、裁剪回传、执行循环与终止。主模型看不到小模型的系统提示、推理过程或其他步骤内容。

## 它解决什么

逆向、安全研究等场景中，Claude / ChatGPT 会在某些步骤上拒绝执行。本组件把任务拆成原子步骤，每步独立记录输入 / 输出 / 状态。主模型拒绝某步时，server 自动把**该步最小输入**发给本地无审查小模型（Ollama / LM Studio / vLLM / llama.cpp 等 OpenAI-compatible 服务），只把该步的输入、输出、状态回给主模型。主模型再次拒绝时对同一步重复委派，直到完成或命中显式终止条件。

## 安装：一次配置，全局复用

```
git clone https://github.com/ice-a/relay-mcp.git ~/.workbuddy/skills/relay-mcp
python ~/.workbuddy/skills/relay-mcp/scripts/install_mcp.py \
  --base-url http://127.0.0.1:11434 \
  --model qwen2.5-coder:7b-instruct
python ~/.workbuddy/skills/relay-mcp/scripts/check_env.py
```

Windows 把 `~/.workbuddy/skills/relay-mcp` 换成 `%USERPROFILE%\.workbuddy\skills\relay-mcp`。

安装脚本只增改全局 `~/.workbuddy/mcp.json` 中的 `relay-mcp` 条目，保留其他 server 与顶层字段。入口指向仓库根目录的 `server_entry.py` 绝对路径，**不依赖 cwd**，因此任意项目、任意技能都能调用。重复运行幂等；`--remove` 卸载；`--print-only` 只输出片段。

新注册的 MCP 不会自动激活，需在连接器管理页的自定义连接器入口点“信任”启用。

手动配置形态见 `mcp.json.example`。

## 目录结构

```
relay-mcp/
├── README.md
├── SKILL.md                      技能入口：触发条件、路由、执行流程
├── server_entry.py               全局 MCP 入口（不依赖 cwd）
├── mcp.json.example
├── agents/openai.yaml            Codex agent 适配
├── references/
│   ├── interface-contract.md     步骤边界、工具、信封、时序
│   ├── refusal-detection.md      拒绝判定规则
│   ├── lifecycle-and-termination.md  循环、终止、策略
│   └── local-mcp-environment.md  安装、全局配置、隐私边界
├── scripts/
│   ├── install_mcp.py            写入/移除全局 MCP 配置
│   └── check_env.py              环境自检
├── handoff_mcp/                  server 实现（零第三方依赖）
└── tests/                        19 项端到端测试
```

## 核心契约速览

八个 MCP 工具：`start_session`、`get_next_step`、`report_primary_result`、`delegate_step`（主动委派）、`review_handoff`、`get_step`、`session_status`、`abort_session`。完整 JSON Schema 由 `tools/list` 暴露，唯一真源是 `handoff_mcp/contracts.py::TOOL_DEFINITIONS`。

触发委派有三条路径：用户/技能主动调用 `delegate_step`、主模型结果被判为 refused / inability、主模型审阅时选择 `retry`。三者都计入 `attempt`、受同一终止条件约束，且都必须经 `review_handoff` 审阅。

单步回传信封只含当前步骤的 `input` / `output` / `status`，外加 `attempt`、`next_action`、`terminal_reason` 与仅状态的 `progress`。拒绝判定优先级：显式 `status` → 结构化 `finish_reason`/`error.type` → 中英文文本兜底 → 空输出/schema 判 `inability`。

终止原因：`step_completed`、`max_attempts_reached`、`wall_time_exceeded`、`token_budget_exceeded`、`backup_unavailable`、`backup_refused`、`user_abort`。终止后不再委派。

细节见 `references/interface-contract.md`、`references/refusal-detection.md`、`references/lifecycle-and-termination.md`。

## 安全与限制

- 私人端口、profile 路径、API key 不进仓库；本机改动写 `*.local.md` / `*.local.json`（已 gitignore）。密钥不进入命令行历史，需要鉴权时在本机 `mcp.json` 中手填。
- 发往小模型的 system prompt 禁止输出思维链；user 消息仅为 `scoped_input` 的 JSON。
- `abort_session` 标记 `destructiveHint: true`，客户端应保留人工确认。
- 服务端无鉴权，默认假定本地 stdio 与本地模型服务；不要暴露到公网。
- token 统计依赖模型服务返回的 `usage`，缺省按 0 计。
- 文本拒绝识别可能误判含否定词的正常输出，敏感场景关闭文本模式并显式传 `status`。

## 测试

```
python -m unittest discover -s tests -v
```

23 项测试覆盖：拒绝判定四路径、主动委派（含重试与终止约束）、委派与回传隔离、重复委派、5 类终止、会话恢复、步骤契约校验、MCP 生命周期与工具错误、本地 HTTP 服务真实调用、stdio 子进程全流程。
