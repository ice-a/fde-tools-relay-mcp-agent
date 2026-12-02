# Claude Code 项目指引

本项目的多 agent 分工、逆向分析边界、证据交接和代码修改规则统一维护在 [AGENTS.md](AGENTS.md)。开始任务前先阅读该文件及相关接口文档，并遵守其中对授权范围、角色权限和交付物的要求。

首次安装先阅读 [INSTALL.md](INSTALL.md)，使用 `python scripts/setup.py install --client claude`，共享运行包安装到 `~/.agents/skills/relay-mcp`，Claude 的 Skill 目录只增加指向它的轻量入口。安装器保留其他 MCP 配置，`doctor` 独立 stdio 自检不等同于宿主已连接。

MCP server 支持共享任务队列、依赖/角色边界、原子认领、租约、进度与用量上报；不会自行创建 Claude Code/Codex agent。单客户端由主 Agent 使用宿主原生能力创建子代理，按 [references/single-client-workflow.md](references/single-client-workflow.md) 直接上报或代报。各执行者使用同一个 session_id 和共享状态目录。详细调用方法见 [references/collaboration-api.md](references/collaboration-api.md)，逆向分工见 [references/multi-agent-workflow.md](references/multi-agent-workflow.md)。
