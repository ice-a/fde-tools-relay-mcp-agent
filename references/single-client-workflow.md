# 一个客户端创建多个子代理

适用于已注册 Relay MCP、具备原生子代理能力的 Codex、Claude Code 等宿主。一个主 Agent 负责协调，宿主负责创建子代理，Relay 负责共享任务状态。不同角色不等于不同模型厂商；本项目不自动跨厂商路由。

## 执行顺序与边界

```text
主 Agent 创建一个 parallel 会话
  ├─ 静态子代理：认领 static，检查源码，写 static.md
  ├─ 动态子代理：认领 dynamic，做运行检查，写 dynamic.md
  └─ 两项完成后创建验证子代理：认领 verify，写 verify.md
主 Agent 复核并向用户汇总
```

主 Agent 先按实际任务确定报告目录，将每份报告的绝对路径放入对应步骤的 `input.payload` 和 `input.constraints.write_paths`。只读分析可共享源码，但报告写入路径不得重叠。不要把整个报告父目录同时分给两个写入步骤。

一个可在本项目执行的起步任务：

| 步骤 | role | 范围与验收 |
|---|---|---|
| `static` | `static-analysis` | 只读检查 `contracts.py`、`engine.py`、`locking.py`；给出认领、租约、并发和 token 校验的证据 |
| `dynamic` | `dynamic-analysis` | 在已启动的本地看板检查首页和 `GET /api/board`；记录状态显示及敏感字段检查，有无浏览器检查需写明 |
| `verify` | `verification` | `input.depends_on=["static","dynamic"]`；独立核对两份报告，区分证据、推断和未验证事项 |

创建参数、依赖位置、状态更新与结果提交遵循 [协作 API](collaboration-api.md)。源码路径必须以用户选定的目标仓库为准，不要默认目标就是共享 Skill 的运行实现。

## 子代理直接调用 Relay

主 Agent 创建真实会话后，将以下内容传入子代理：

- `session_id`、本轮唯一的 `agent_id`、角色和任务范围。
- 共享 Skill 的绝对路径，以及报告文件的绝对路径。
- `claim_next_step` 的调用要求与每次认领返回的 `claim_token` 规则。
- 进度和续租要求：每个里程碑或不超过五分钟更新一次；失去租约后停止工作。
- 只报告实际可确认的模型、累计 Token 和费用，未知不填。

子代理先认领再执行，完成后携带 owner 和当前 token 调用 `report_primary_result(status="success")`。`step=null` 仅表示当前无匹配的 ready 步骤，不能等同于整个会话完成。

主 Agent 等待分析步骤真实完成后，再启动验证子代理。只有验证完成后才汇总最终结论。宿主缺少并行子代理工具或达到并发上限时，明确报告；必要时顺序执行，不伪装成并行。

## 主 Agent 代报模式

若子代理能执行任务但拿不到 MCP 工具，主 Agent 可代为：

1. 使用每个执行实例对应的唯一 `agent_id` 认领，分别保存 step 和 token。
2. 将任务输入和报告路径交给实际创建的子代理执行。
3. 收到子代理里程碑、消息或结果后，将真实信息写入对应步骤；摘要注明「主 Agent 代报」。
4. 核实子代理仍在执行时按期续租；失联、失败或续租失败时停止对应工作，不用虚构百分比保持假活跃。
5. 读取报告并核实完成条件后，代提交成功结果。

此模式只同步收到的信息。若宿主仅在子代理结束时返回结果，看板不能展示其内部连续进度；应保留最近已知状态，并明确上报粒度。不能把主会话总 Token 复制到每个子代理，也不能将订阅费用分摊后称为实际消耗。

## 可复用指令

协调者使用 [agents/coordinator.md](../agents/coordinator.md)，执行者使用 [agents/worker.md](../agents/worker.md)。这些是跨工具可读的角色指令，不是某一宿主的原生子代理配置文件。

若希望长期固定宿主专用角色，可按该宿主格式另建原生配置；仍以本文件的任务、依赖、认领和上报协议连接 Relay。原生子代理活动不会自动出现在看板，必须直接上报或由主 Agent 代报。
