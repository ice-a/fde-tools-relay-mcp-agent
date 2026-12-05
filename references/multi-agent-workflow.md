# 逆向任务的多 agent 协作方案

## 目标和现状

本仓库通过 MCP stdio 提供共享步骤队列、依赖/角色/写入边界、原子认领、租约、进度和用量记录，并提供本地任务与文档管理工作台。执行适配器将日志和分析产物归档到状态目录的 `evidence/`，可通过任务卡查看。真实 Agent 由宿主启动，所有协作客户端使用同一个绝对状态目录。[执行适配与证据](execution-tools.md)

由协调 agent 建立 `execution_mode="parallel"` 会话。可在一个客户端中使用宿主原生子代理，也可在 Codex、Claude Code 等工具中分别运行 worker。单客户端流程见 [single-client-workflow.md](single-client-workflow.md)。所有执行者连接同一个状态目录，传递同一个 session_id，通过 `claim_next_step` 领取就绪工作。共享目录内并行改代码时，使用独立 worktree/分支；分析结论通过 artifact 文件交接。完整工具参数见 [collaboration-api.md](collaboration-api.md)。

## 建议分工

| 角色 | 输入边界 | 交付物 | 默认权限 |
|---|---|---|---|
| 协调/整合 | 用户目标、各 agent 摘要 | 拆分计划、冲突裁决、最终结论 | 分配工作、审阅、整合 |
| 静态分析 | 指定二进制/源码及哈希 | 地址/调用链/伪代码/证据 | 只读 |
| 动态分析 | 指定实验环境和复现输入 | hook/trace/观察日志及复现条件 | 仅限授权沙箱 |
| 协议/算法 | 指定证据 artifact | 字段表、状态机、算法假设、向量 | 只读分析 |
| 实现 | 明确模块和接口 | 代码改动、使用说明 | 仅分配文件 |
| 独立验证 | 版本化实现和测试向量 | 复测记录、反例、差异 | 默认只读 |

小任务可合并角色，但每个交付物仍要有唯一负责人。静态分析与动态分析可以并行；算法推导依赖它们的证据；实现依赖已标记置信度的结论；独立验证在实现冻结后进行。

## 标准任务卡

每个 agent 收到一张单步任务卡，字段如下：

```json
{
  "task_id": "sample-001.static.entrypoint",
  "role": "static-analysis",
  "goal": "定位指定样本的请求签名生成入口",
  "scope": {"sample_sha256": "...", "files": ["artifact://sample.bin"]},
  "depends_on": [],
  "constraints": ["只分析本地样本", "不修改仓库代码"],
  "expected_output": {
    "type": "markdown",
    "done_when": "列出可复核的入口地址、调用链、证据和置信度"
  },
  "owner": "static-analysis-agent"
}
```

真实使用时用样本哈希或受控 artifact 引用替换示例值。不要把密钥、完整私有对话或不必要的样本副本放进任务卡。

## 交付格式

每项结论标注为 **观察**、**推断** 或 **待验证**，并记录：

- 样本/构建哈希、工具及版本、环境和时间。
- 地址、符号、请求字段、日志行或其他能复查的证据位置。
- 复现输入、预期结果和实际结果。
- 置信度及替代解释；失败尝试也要记录。
- artifact 路径或稳定 ID，以及下游可直接消费的摘要。

协调 agent 只整合可追溯结论。若两个 agent 的证据冲突，保留两边原始依据并安排验证任务。

## MCP 步骤映射

把静态分析、动态分析、协议推导、实现和验证分别登记为步骤，`depends_on` 表示先后关系。`payload` 只放本步最小输入；前序成果用 artifact ID 或用户指定路径引用。并行任务在全部依赖 completed 后才可认领；`role`、可选 `owner` 和 `constraints.write_paths` 进一步约束认领边界。每次认领生成 claim_token，worker 上报或提交时必须原样携带。

## 让多个客户端使用

服务使用标准 MCP stdio transport。按 [INSTALL.md](../INSTALL.md) 运行 `scripts/setup.py install --client codex|claude|cursor|workbuddy|generic`；共享包默认在 `~/.agents/skills/relay-mcp`。`scripts/client_config.py` 仍可只生成配置片段，`scripts/install_mcp.py` 保留旧 WorkBuddy 安装兼容。各客户端分别注册，并确保 `HANDOFF_STATE_DIR` 是同一个绝对目录。任务板使用同一目录，只显示标题/动作和遥测，不展示 payload 和产物正文。

## 后续开发顺序

已实现：多客户端配置、claim/lease、并发状态锁、依赖与声明范围冲突检查、可视化进度、已知用量记录。

后续可扩展：artifact 内容存储与版本化、可选外部 agent runner、宿主用量 hook、异步备选模型执行池、跨机器任务服务。当前不将这些列为已完成能力。
