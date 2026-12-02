# 本机 MCP 环境与跨项目复用

Codex、Claude Code、Cursor、WorkBuddy 和其他 stdio 客户端优先按 [INSTALL.md](../INSTALL.md) 使用统一安装器。共享包安装到 `~/.agents/skills/relay-mcp`，通过同一个绝对 `HANDOFF_STATE_DIR` 协作，任务板读取同一目录展示状态。API 详见 [collaboration-api.md](collaboration-api.md)。

## 一次安装，全局可用

在已下载的仓库根目录选择实际使用的客户端：

```
python scripts/setup.py install --client codex
python scripts/setup.py install --client claude
python scripts/setup.py install --client cursor
python scripts/setup.py install --client workbuddy
python scripts/setup.py install --client generic
```

注册和验证是不同阶段。安装器只配置选中的宿主；`generic` 输出通用配置供其他工具导入。相同配置重复运行不重写，其他 MCP 条目保留。独立自检使用已安装入口：

```
python scripts/setup.py doctor --client claude
```

通过后仍需在宿主确认连接，必要时重开会话。安装器不读取私有对话、不获取 API Key、不启动付费模型。

## 旧 WorkBuddy 入口

已有用户可继续使用以下脚本，它们仅用于旧 WorkBuddy 流程，不是跨客户端安装器：

```
python scripts/install_mcp.py --print-only
python scripts/check_env.py
```

`install_mcp.py` 默认操作 `~/.workbuddy/mcp.json`，保留原备选模型选项；`--remove` 移除旧注册，`--print-only` 不写配置。`check_env.py` 的模型连通检查只属于此兼容流程；新安装的 `setup.py doctor` 不要求备选模型在线。

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `HANDOFF_STATE_DIR` | 新统一安装为 `~/.agents/relay-mcp/state` | 各客户端与任务板共享的绝对目录；已有旧安装保持其显式配置 |
| `PYTHONUTF8` | 客户端生成器设为 `1` | 保持 Windows stdio UTF-8 |
| `RELAY_DASHBOARD` | `auto` | 首次成功调用打开工作台。`server` 只启动服务，`off` 关闭自动启动 |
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
- 会话状态落在共享状态目录的 `<session_id>.json`，跨进程可恢复，属于本机私有数据。源码直接启动在新目录不存在且旧目录已存在时兼容旧目录；不自动迁移或合并。

## 调试与测试

```
python -m unittest discover -s tests -v
python scripts/install_mcp.py --mock '[{"content":"{\"answer\":1}"}]' --print-only
```

mock 模式无需启动本地模型即可跑通完整交接流程。
