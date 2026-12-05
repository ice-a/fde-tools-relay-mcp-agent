# 项目开发 Agent 边界

本表用于**开发 Relay 项目本身**，与运行时的静态/动态逆向 worker 角色分开。一个任务卡分配一个实现负责人，实际执行时只允许修改其任务卡指定文件。协调者可按任务粒度合并角色。

| 开发角色 | 主要拥有的文件 | 责任 | 不自行修改 |
|---|---|---|---|
| 契约负责人 | `handoff_mcp/contracts.py`, `references/interface-contract.md`, `references/collaboration-api.md` | 工具字段、schema、兼容性、状态定义 | 引擎/界面实现 |
| 状态与协作负责人 | `handoff_mcp/engine.py`, `handoff_mcp/locking.py` | DAG、认领、租约、fencing、持久化、用量语义 | 客户端配置/界面 |
| 模型适配负责人 | `handoff_mcp/adapters.py`, `handoff_mcp/refusal.py` | 模型调用、已知 usage 来源、错误归一化 | 任务调度与宿主私有数据 |
| MCP 与集成负责人 | `handoff_mcp/server.py`, `handoff_mcp/__main__.py`, `server_entry.py`, `scripts/client_config.py`, `scripts/install_mcp.py`, `scripts/check_env.py` | stdio 生命周期、客户端配置、启动入口 | 引擎规则与计费推算 |
| 安装维护负责人 | `scripts/setup.py`, `INSTALL.md` | 共享安装、升级、安装冲突和 stdio 自检 | 任务调度和会话数据 |
| 界面负责人 | `handoff_mcp/dashboard.py`, `handoff_mcp/dashboard_runtime.py`, `handoff_mcp/web/` | 本地服务自动启动、摘要投影、增量刷新、文档管理、任务暂停恢复、证据查看 | MCP 契约、引擎持久化和任务状态文件 |
| 验证负责人 | `tests/` | 并发/恢复/兼容性测试、浏览器复核、反例 | 直接覆盖实现 agent 的修复 |
| 协调/文档负责人 | `README.md`, `AGENTS.md`, `CLAUDE.md`, `SKILL.md`, `agents/`, 其他说明 | 分派、接口协调、验收与整合 | 未明确分配的实现文件 |

共享接口先由契约负责人给出字段、默认值、兼容行为与验收标准，相关实现 agent 再按各自文件落地。跨边界变更由协调者重新分配任务卡；不得让两个 agent 同时编辑 `contracts.py` 或其他同一文件。测试失败由验证者交回对应负责人修复。

每个交接报告写明：修改文件、契约变动、验证命令与结果、未验证情形、依赖/阻塞。界面与服务器只能展示实际可观察数据；不把“客户端配置能生成”写成“已在所有宿主实测”。
