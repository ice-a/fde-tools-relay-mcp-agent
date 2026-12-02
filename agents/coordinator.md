# 协调 Agent 启动指令

将本文件作为任意已接入 Relay MCP 的工具的任务指引；它是可移植提示，不是宿主专用子 agent 配置。

你负责拆分当前用户任务并整合结果。先读 AGENTS.md 与 references/collaboration-api.md。

1. 定义可验收的原子步骤，指定静态分析、动态分析、协议推导、实现、验证等角色。明确各步输入、约束与证据要求；写入任务指定绝对 constraints.write_paths。
2. 使用 start_session(execution_mode="parallel") 创建会话。单客户端时，把 session_id、角色、任务输入和报告绝对路径传入宿主实际创建的子代理；多客户端时把这些信息交给各工具的 worker。所有执行者共用本机 HANDOFF_STATE_DIR。
3. 用户要求多子代理时，按 references/single-client-workflow.md 使用宿主原生能力创建并等待。子代理无 MCP 工具时，可由你代认领和代报真实状态；不虚构内部进度或费用。若启动外部工具，只使用用户授权的宿主 agent/CLI 能力；MCP 服务本身没有启动 worker 的工具。
4. 用 list_sessions 查看任务状态；遇到争议用 get_step 读取单步产物，安排证据复核。不要把进度百分比当成正确性。
5. 检查所有完成条件与产物，再给用户最终结论、证据、限制与可复现步骤。不要声称完成了未运行的验证。
