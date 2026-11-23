# 本机 MCP 环境与跨项目复用

## 一次安装，全局可用

本仓库可 clone 到用户级 skills 目录，作为技能包使用：

```
# WorkBuddy / Codex 通用
git clone https://github.com/ice-a/relay-mcp.git ~/.workbuddy/skills/relay-mcp
# Windows
git clone https://github.com/ice-a/relay-mcp.git %USERPROFILE%\.workbuddy\skills\relay-mcp
```

然后注册 MCP（写入全局 `~/.workbuddy/mcp.json`）：

```
python ~/.workbuddy/skills/relay-mcp/scripts/install_mcp.py \
  --base-url http://127.0.0.1:11434 \
  --model qwen2.5-coder:7b-instruct
```

安装脚本只增改 `mcpServers.relay-mcp`，保留其他 server 与顶层字段；入口用绝对路径指向 `server_entry.py`，**不依赖 cwd**，因此任何项目、任何技能都能调用同一份 MCP 配置。重复运行是幂等的；`--remove` 卸载；`--print-only` 只输出片段供手工合并。

安装后自检：

```
python ~/.workbuddy/skills/relay-mcp/scripts/check_env.py
```

新注册的 MCP 不会自动激活，需要在连接器管理页的自定义连接器入口点“信任”启用。

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `HANDOFF_BACKUP_MODE` | `openai` | `openai` 或 `mock` |
| `HANDOFF_BACKUP_BASE_URL` | `http://127.0.0.1:11434` | OpenAI-compatible 基址 |
| `HANDOFF_BACKUP_MODEL` | `qwen2.5-coder:7b-instruct` | 本地小模型名 |
| `HANDOFF_BACKUP_API_KEY` | 空 | 可选；需要鉴权时在本机 mcp.json 中手填 |
| `HANDOFF_BACKUP_TIMEOUT_MS` | `120000` | 单次调用超时 |
| `HANDOFF_BACKUP_MAX_TOKENS` | `4096` | 单次输出上限 |
| `HANDOFF_BACKUP_TEMPERATURE` | `0.2` | 采样温度 |
| `HANDOFF_MOCK_SEQUENCE` | `[]` | mock 模式结果序列，仅测试用 |

## 隐私边界

- 私人端口、profile 路径、API key 不进仓库；本机改动写 `*.local.md` 或 `*.local.json`，这些文件已被 `.gitignore` 排除。
- 安装脚本不接收 `--api-key` 参数，避免密钥进入命令行历史；如需鉴权，直接在本机 `mcp.json` 的 env 中填写。
- 服务端无鉴权，默认假定本地 stdio 与本地模型服务；不要暴露到公网。
- 会话状态落在 `~/.workbuddy/relay-mcp/sessions/<session_id>.json`，跨进程可恢复，属于本机数据。

## 调试与测试

```
python -m unittest discover -s tests -v
python scripts/install_mcp.py --mock '[{"content":"{\"answer\":1}"}]' --print-only
```

mock 模式无需启动本地模型即可跑通完整交接流程。
