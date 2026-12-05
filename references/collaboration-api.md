# 多客户端协作与可观测性

## 运行与接入

Python 3.10+，无第三方运行依赖。按 [INSTALL.md](../INSTALL.md) 使用 `scripts/setup.py` 安装到 `~/.agents/skills/relay-mcp`，新安装的共享状态默认在 `~/.agents/relay-mcp/state`。所有客户端是本机独立 stdio MCP 进程，通过**同一绝对状态目录**协作。源码直接启动仍兼容已有旧目录，显式 `HANDOFF_STATE_DIR` 或 `--state-dir` 优先。stdio 只输出 UTF-8 JSON-RPC，界面在单独进程运行。单客户端也可由宿主创建原生子代理，见 [single-client-workflow.md](single-client-workflow.md)。

```powershell
python scripts/client_config.py --client codex
python scripts/client_config.py --client claude
python scripts/client_config.py --client cursor
```

生成器输出绝对 Python/入口路径与统一状态目录。`--output <新文件>` 可保存片段；文件已存在则拒绝覆盖。Codex 片段合并到用户的 `~/.codex/config.toml`；Claude Code JSON 可合并到项目 `.mcp.json`；Cursor / 通用 JSON 请合并到各客户端的 MCP 配置。保留其他 server。`--state-dir` 必须在各处一致。不要用 shell 重定向直接覆盖已有客户端配置。

也可以使用已安装 CLI 注册；把以下 Python、入口和目录替换为生成器输出的绝对路径：

```powershell
codex mcp add relay-mcp --env "HANDOFF_STATE_DIR=C:/absolute/shared/state" --env "PYTHONUTF8=1" -- "C:/absolute/python.exe" "C:/absolute/server_entry.py"
claude mcp add --scope user --env "HANDOFF_STATE_DIR=C:/absolute/shared/state" "PYTHONUTF8=1" --transport stdio relay-mcp -- "C:/absolute/python.exe" "C:/absolute/server_entry.py"
```

上述 CLI 语法已按本机安装版本的 `--help` 检查；各客户端实际启用可能需要确认/重启。本次实现的自动化测试覆盖 MCP stdio 协议，不等同于在每个宿主内完成了一次真实模型任务。

首次成功调用自动打开工作台，以返回的 `dashboard_url` 为准。默认端口 8765 被占用时自动另选。同一状态目录下的客户端复用服务。配置 `RELAY_DASHBOARD=server` 可只启动服务，`off` 关闭自动启动。`GET /api/board` 提供只读摘要，显示用户填写的标题、路径和状态，省略 payload、结果正文和 claim_token。

用户要求检查软件时用 `update_relay(mode="check")`，要求升级时用 `mode="apply"`。重连后按 `initialize.serverInfo.version` 核对版本。上报任务里程碑使用下文的认领和进度接口。

## 推荐完整调用

协调 agent 先创建一个并行会话（以下均为 MCP 工具参数，不是 shell 命令）：

```json
{
  "task": "分析本地授权样本",
  "execution_mode": "parallel",
  "steps": [
    {"id": "static", "goal": "定位入口和调用链", "role": "static-analysis",
     "input": {"goal": "定位入口和调用链", "payload": {"sample_ref": "sample-001"}}},
    {"id": "dynamic", "goal": "记录运行轨迹", "role": "dynamic-analysis",
     "input": {"goal": "记录运行轨迹", "payload": {"environment_ref": "lab-001"}}},
    {"id": "verify", "goal": "交叉验证结论", "role": "verification",
     "input": {"goal": "交叉验证结论", "depends_on": ["static", "dynamic"]}}
  ]
}
```

把返回的 `session_id` 交给各客户端。静态分析 agent 调用 `claim_next_step`：

```json
{"session_id":"<返回的会话ID>","agent_id":"codex-static-run-001","role":"static-analysis","model":"<实际模型>","lease_seconds":900}
```

返回 `step` 或 `null`。`null` 表示当前没有匹配的 ready 任务，不表示整个会话已完成；用 `session_status` 或 `list_sessions` 检查。认领返回的 `step.input` 是该步输入，`step.claim_token` 用于后续写入。角色必须匹配已指定角色；未指定角色的步骤可由任何角色认领。预先指定 `owner` 时只可由对应 agent 认领。

每个里程碑或每 5 分钟至少调用一次 `update_step_progress`：

```json
{"session_id":"<会话ID>","step_id":"static","agent_id":"codex-static-run-001","claim_token":"<本次认领返回值>","progress_percent":45,"message":"已定位入口，正在核对交叉引用","model":"<实际模型>","input_tokens":1200,"output_tokens":240,"cost":0.01,"currency":"USD"}
```

Token、费用、模型未知时省略对应字段。百分比仅允许 0–99。用量是本步骤累计值，重复提交相同数值不会重复计数，较小数值会被拒绝；费用需同时或先前提供币种，币种不可中途变更。来自客户端的用量标为 `agent_reported`；备选接口返回的用量单独列为 `model_api`，测试数据标为 `mock`。未提供 usage 的接口不展示伪造的零用量；已知的零可以显示。

完成后调用 `report_primary_result`，携带 `agent_id` 与 `claim_token`，显式 `status="success"`，`result` 仅含本步骤产物和 evidence/artifact 引用。步骤变为 completed，进度置为 100，依赖它的步骤才能被认领。未完成不应提交 success。

## 并发与过期

- 每次写入用线程锁与 OS 文件锁串行化；会话 JSON 临时写入再原子替换。该方案面向同一机器的本地文件系统，不支持网络共享目录/分布式节点。
- 认领检查前序步骤全部 completed。`constraints.write_paths` 的绝对路径相同或父子重叠时不同时认领。它是声明式调度边界，不是文件系统访问控制，也不解析软链接别名；实际执行仍依靠宿主 sandbox/worktree。
- 运行租约默认 900 秒，可设 30–3600 秒；上报进度续租。过期步骤在下一次认领时重新进入候选，旧 claim_token 无法再写。worker 自己也应监控租约：续租失败后立即停止工作，重新认领后才能继续。服务无法杀掉外部工具中的旧进程。
- 并行会话默认总时限 4 小时，串行保持默认 10 分钟；均可在创建时通过 policy.max_wall_time_ms 显式覆盖。时限在交互时检查，不是后台定时器。
- 每次认领生成新的 fencing token，即使同一个 agent_id 重用，旧运行实例也无法提交过期结果。
- 待审阅的 delegated 步骤保留 owner 和产物，不自动重新执行；原 owner 用 token 完成审阅。
- 旧串行会话保持原有 `get_next_step` 流程。`parallel` 会话的 `get_next_step` 返回 null，应使用认领接口。`delegate_step` 只对已认领并行步骤可用。
- 备选模型调用仍同步执行，期间持有目录写锁；其他工具写操作可能得到“目录正忙，请稍后重试”。外部客户端在认领后独立工作可并行，备选模型调用未做并发池。

`agent_id` 与 token 用于合作客户端的并发隔离，不是多租户鉴权：同一本机用户仍可读取会话文件。会话目录不应共享给不可信用户。

## 暂停与续跑

`pause_session` 暂停整个会话，保留完成产物、用量和认领历史，撤销未完成步骤的凭证。`resume_session` 接受按步骤 ID 提供的 `inputs`，合并到未完成步骤的 `payload`。暂停期间不计总时限，已耗尽预算通过 `policy` 显式增加。

并行工作者在恢复后重新 `claim_next_step`，继续携带新凭证写入。已委派待审阅的结果保留，原负责人通过 `get_step` 获取新凭证后审阅。顺序会话使用恢复信封和 `get_next_step` 返回的新凭证。`get_step.history` 返回状态恢复与认领记录，已完成步骤不能通过恢复接口修改输入。

执行适配可同时传 `session_id` 与 `step_id`，将 `relay:evidence:<id>` 加入步骤的 `analysis_artifacts`。工作台提供日志和证据文件入口。记忆 `evidence` 可引用同一记录。[执行适配](execution-tools.md)

## 用量与进度的解释

工作台每 2 秒刷新。总体百分比为步骤自报百分比的等权平均，并非预计完成时间。工作中 agent 数按有效 owner 去重；租约到期单独提示。Token 和费用是**已知部分**，各币种分别合计，不做汇率换算。订阅工具若不提供会话用量或实际费用，会显示未上报；该看板不会读取其他应用的私有历史或推算账单。

`list_sessions` 返回各客户端的状态摘要。步骤可用普通路径、用户指定的 ID 或文档库快照交接产物。Relay 1.4 的文档和记忆快照保存在同一状态目录的 `library/`。任务板只公开格式匹配的版本化知识引用，资料正文在用户打开文档库之后读取。[文档库使用说明](knowledge-library.md)
