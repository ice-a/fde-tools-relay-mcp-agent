---
name: relay-mcp
description: "使用 Relay MCP 协调授权逆向分析或编码任务中的单客户端子代理、多客户端 worker：分配角色与写入边界，按依赖认领步骤，上报进度、实际模型和已知用量，在本地任务板查看结果。适用于多 agent 协作、子代理任务板和跨工具交接。"
metadata:
  display_name_zh: "多 Agent 协作任务板"
  display_name_en: "Relay Agent Workspace"
  version: "1.5.0"
---

# relay-mcp

首次安装读取 [INSTALL.md](INSTALL.md)，从已下载仓库运行统一安装器；共享包默认位于 `~/.agents/skills/relay-mcp`，新安装的状态位于 `~/.agents/relay-mcp/state`。根据当前客户端选择一项：

```
python scripts/setup.py install --client codex
python scripts/setup.py install --client claude
python scripts/setup.py install --client generic
```

只配置用户选定的客户端。共享安装和宿主发现入口是两层结构，不假定所有工具会扫描 `.agents`。安装后运行相同客户端的 `doctor`；新注册的 MCP 可能需在宿主确认/启用或新建会话。所有 worker 和看板使用相同的绝对状态目录。

单客户端使用宿主原生子代理；多客户端由各工具运行 worker。Relay 本身不创建子代理、不启动外部客户端、不自动切换模型厂商。子代理无法访问 MCP 时，由协调者按真实执行信息代认领和代报。详细流程见 [单客户端工作流](references/single-client-workflow.md)。

用户说「打开工作台」时，调用 `list_sessions` 并给出返回的 `dashboard_url`。默认桌面环境会自动打开一次。同一状态目录的后续调用复用该地址。

用户说「更新任务进度」时，用已认领步骤的 `agent_id` 和 `claim_token` 调用 `update_step_progress`。用户说「检查 Relay 软件更新」时，调用 `update_relay(mode="check")`。用户要求升级软件时才用 `mode="apply"`，报告 `previous_version`、`installed_version` 和是否需要重连。旧版没有此工具时，按 [INSTALL.md 第 6 节](INSTALL.md#6-升级与解除注册) 从新版源码首次升级。

## 分组文档库与模板

从链接建库、复用经验或启动领域任务时，先确定项目与分组。使用 `import_document` 保存正文，`search_knowledge` 检索指定分组，`read_document` 定位版本和章节。Agent 对照来源后用 `save_memory` 写入经验。项目已验证的结论附实际测试或观察记录。任务结果的 `artifacts` 可引用工具返回的快照。软件开发、Web 和移动端的步骤可用 `list_task_templates` 查看，通过 `start_session(template=..., project=..., task=...)` 启动。[文档库和任务模板](references/knowledge-library.md)

## 多 agent 协作流程

1. 协调 agent 读取 `AGENTS.md` 和 `references/collaboration-api.md`，按目标拆步骤并指定 `role`、依赖和绝对 `constraints.write_paths`；不要让多个写入任务同时修改同一声明范围。
2. `start_session(..., execution_mode="parallel")`；单客户端由协调者把真实 session_id 和任务卡传给实际创建的子代理，多客户端交给各工具的 worker。各执行者共用 HANDOFF_STATE_DIR。
3. Worker 用 `claim_next_step(session_id, agent_id, role, model?)` 领取匹配的 ready 步骤。agent_id 对当前运行实例唯一；实际模型未知则省略，不能猜。
4. 执行时用 `update_step_progress` 提供本步进度 0–99 和脱敏当前动作；每 5 分钟或里程碑至少续租一次。所有写操作携带本次认领返回的 claim_token 与 agent_id。
5. token 和费用仅报告已知的本步累计数，费用须指定币种；未知时省略。不要读取其他宿主的私有历史，也不要从订阅或模型名推测账单。
6. 完成后 `report_primary_result(..., status="success", agent_id, claim_token)` 提交证据/产物，服务端置 100 并开放后续依赖。未完成不得报告 success。
7. `step=null` 仅表示当前无 ready 任务，用 `session_status` 判断是否完成。失去租约后停止执行，重新认领后才能继续；旧 token 不再有效。
8. 协调 agent 通过 `list_sessions` 或任务板审阅摘要，并在需要时 `get_step` 检查单步产物；最终结论由协调 agent 负责。

## 何时使用

- 逆向/编码任务可拆成多个有边界、可验证的工作单元，需要在不同工具间协作。
- 用户明确要求“这一步交给本地模型”“主模型不做的步骤用小模型接手”。
- 需要可审计的拒绝/委派记录与明确终止条件。

不适用：单步即可完成的简单改动；未经用户授权的目标或超出宿主权限的操作。

## 任务路由

| 任务 | 读取 |
|---|---|
| 安装、升级、解除注册、GitHub 分发 | `INSTALL.md` |
| 单客户端创建原生子代理、主 Agent 代报 | `references/single-client-workflow.md` |
| 多 agent 认领、租约、进度、模型、用量、任务板 | `references/collaboration-api.md` |
| 逆向分析角色与证据交接 | `references/multi-agent-workflow.md` |
| 步骤边界、工具参数、回传信封、交接时序 | `references/interface-contract.md` |
| 拒绝判定规则（显式 / 结构化 / 文本 / schema） | `references/refusal-detection.md` |
| 循环、终止原因、策略字段 | `references/lifecycle-and-termination.md` |
| 安装、全局 MCP 配置、隐私边界、调试 | `references/local-mcp-environment.md` |

## 兼容的串行交接流程（自定义 steps 的 sequential 会话）

使用 `template` 创建的会话遇到无法完成的步骤时，进入 `paused` 并保留 `pause_reason`。用 `resume_session` 补充本步输入后续跑，按恢复后返回的凭证提交。

1. **拆步骤**：每个 step 只含一个原子目标，`depends_on` 只能引用前序步骤 id。
2. `start_session(task, steps, policy?)`，取回 `next_step`。
3. 执行当前步骤：
   - **主动委派**：用户明确说“这步交给本地模型”，或主模型预判该步会被拒绝 → `delegate_step(session_id, step_id, reason="...", feedback?)`，跳过主模型尝试，server 直接委派小模型。
   - 能完成 → `report_primary_result(..., status="success")`。
   - 被拒绝 / 无法继续 → `report_primary_result(..., status="refused"|"inability", reason="...")`，server 自动委派本地小模型。
4. 收到 `status="delegated"` 的信封后：
   - 认可 → `review_handoff(..., decision="accept")`。
   - 不认可或再次拒绝 → `review_handoff(..., decision="retry", feedback="具体补充要求")`，server 对同一步发起下一轮委派。
5. `get_next_step` 推进下一步，重复 3–4。
6. 遇到 `next_action="stop"` 或 `terminal_reason` 非 null：按终止原因向用户说明，**不得继续委派**。

## 硬规则

- 只把当前步的 `input` 当本步上下文；不要污染其他步骤的载荷。
- `status` 必须显式传；文本拒绝识别只做兜底。
- 主动委派后仍必须 `review_handoff(accept|retry)`，不能跳过审阅直接推进下一步。
- `terminal_reason` 是唯一终止权威；不要自行判断“差不多了”就绕过 review。
- 暂停用 `pause_session`，恢复用 `resume_session`。并行步骤恢复后重新认领，顺序步骤使用返回信封中的新 `claim_token`。
- 公共组通过 `public_groups` 显式选择。`library_review_queue` 查看来源变化和冲突记忆，复核后再更新记忆。
- 调用执行适配前用 `tool_environment` 检查工具。将 `relay:evidence:<id>` 产物写入任务结果或记忆 `evidence`。[执行适配](references/execution-tools.md)
- 用户中止时调用 `abort_session`，不要靠不回复结束。
- 向用户展示委派结果时说明 `actor`、`attempt` 与 `refusal.reason`，便于审计。
- 本机端口、密钥、profile 路径写 `*.local.md`，不得进仓库。
