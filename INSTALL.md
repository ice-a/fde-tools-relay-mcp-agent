# 安装与跨工具使用

本指南供用户和具备终端、文件权限的 Agent 执行。先下载仓库，再在仓库根目录运行统一安装器。安装不调用付费模型，不要求提供 API Key，也不自动启动其他客户端。

也可以打开[项目安装页面](https://ice-a.github.io/fde-tools-relay-mcp-agent/#install)，选择客户端和操作系统，复制对应命令或给 Agent 的安装提示词。

## 安装位置

```text
~/.agents/
├── skills/relay-mcp/           共享 Skill、MCP 实现、脚本和文档
│   ├── SKILL.md
│   ├── server_entry.py
│   ├── handoff_mcp/
│   └── scripts/setup.py
└── relay-mcp/
    ├── state/                 所有已注册客户端共用的会话数据
    ├── clients/               通用 MCP 配置片段
    └── install.json           安装记录，非任务状态
```

Windows 的 `~` 对应用户主目录。安装器使用实际运行它的 Python 绝对路径；安装后保留该 Python 环境。从其他目录安装时，运行文件独立复制到共享目录，因此删除最初下载的仓库不会破坏 MCP 入口。若仓库本身就在目标安装目录，则原地注册，需保留该目录。

## 1. 获取源码并安装

需要 Python 3.10+。下载源码 ZIP 并解压，或执行下列命令。需要固定版本时，在克隆后检出对应发布标签或 commit。

```text
git clone https://github.com/ice-a/fde-tools-relay-mcp-agent.git
cd fde-tools-relay-mcp-agent
```

选择实际使用的客户端，不自动修改未选中的工具配置：

```powershell
# Codex：需要本机已安装 codex CLI，由官方 CLI 管理 TOML
python scripts/setup.py install --client codex

# Claude Code
python scripts/setup.py install --client claude

# Cursor
python scripts/setup.py install --client cursor

# WorkBuddy
python scripts/setup.py install --client workbuddy

# 多个客户端共用一份安装和状态
python scripts/setup.py install --client codex --client claude --client cursor

# 其他工具：只生成通用 MCP 配置，随后按该工具说明导入
python scripts/setup.py install --client generic
```

如果命令名是 `python3`，用它替换上述 `python`。安装器仅使用 Python 标准库。`--client generic` 不声称已注册未知宿主，也不代表该宿主能自动发现 Skill 或创建子代理。

### 各客户端写入位置

| 客户端 | MCP 配置 | Skill 发现方式 |
|---|---|---|
| Codex | `~/.codex/config.toml`；设置 `CODEX_HOME` 时遵循它 | 共享目录 `~/.agents/skills/relay-mcp` |
| Claude Code | `~/.claude.json` 的用户级 `mcpServers` | 在 `~/.claude/skills/relay-mcp/SKILL.md` 写入轻量入口 |
| Cursor | `~/.cursor/mcp.json` | 在 `~/.cursor/skills/relay-mcp/SKILL.md` 写入轻量入口 |
| WorkBuddy | `~/.workbuddy/mcp.json` | 在 `~/.workbuddy/skills/relay-mcp/SKILL.md` 写入轻量入口 |
| 通用 | `~/.agents/relay-mcp/clients/generic.mcp.json` | 由宿主导入，或明确让 Agent 读取共享 `SKILL.md` |

轻量入口只指向共享安装，不复制另一套运行文件。不同工具仍保留自己的 MCP 注册位置。安装到 `.agents` 不代表所有工具都会自动扫描该目录。

Claude 使用自定义配置位置、其他 JSON 宿主或项目级配置时，显式指定配置文件：

```powershell
python scripts/setup.py install --client claude --config /absolute/project/.mcp.json
python scripts/setup.py install --client generic --config /absolute/client/mcp.json
```

Windows 可将示例路径换成 `C:/...`。`--config` 只允许搭配一个客户端；Codex 的文件名必须是 `config.toml`。不要把通用 JSON 直接写入采用不同 schema 的客户端；先生成片段，再按宿主文档转换。

### 重复安装、冲突与备份

- 相同配置重复安装不重写目标条目，保留其他 MCP server 和配置字段。
- 已存在不同的 `relay-mcp` 条目，或共享文件存在本地改动时，默认报错并保留原内容。
- 非本安装器管理的已有共享目录不会被覆盖，即使指定 `--replace` 也会拒绝；可使用新的 `--agents-dir`，或在该仓库自身作为安装源时原地注册。
- 确认需要替换后使用 `--replace`。被替换的配置和本地修改文件会在原文件旁留下 `.relay-backup-*` 备份；备份可能包含配置中的凭据，应按私有文件保管。
- 多客户端安装逐个写入并记录成功结果。若后续客户端失败，先前成功的注册仍有效；解决报错后重新运行即可。安装不是跨多个文件的事务。

```powershell
python scripts/setup.py install --client claude --replace
```

### 自定义共享目录和隔离安装

```powershell
python scripts/setup.py install --client claude --agents-dir /absolute/shared/.agents
python scripts/setup.py install --client generic --home /absolute/test-home
```

`--agents-dir` 只改变共享安装根目录，客户端配置仍在用户目录。`--home` 同时重定向共享目录和客户端配置，用于隔离测试或显式指定用户根目录，不修改系统 `HOME`。这两个参数也需用于后续 `doctor`、`uninstall`。

Codex 只自动扫描其支持的 Skill 位置。自定义共享根目录后，可明确让它读取安装输出的 `SKILL.md`，不要声称自定义目录也会自动发现。

## 2. 验证安装

```powershell
python scripts/setup.py doctor --client codex
python scripts/setup.py doctor --client claude
python scripts/setup.py doctor --client cursor
python scripts/setup.py doctor --client workbuddy
python scripts/setup.py doctor --client generic
```

只验证已安装的客户端。自检检查配置与安装记录是否匹配，并从独立工作目录启动实际安装的 stdio 入口，执行 `initialize`、`tools/list` 和只读 `list_sessions`。不调用备选模型，也不创建演示会话。

`host_connection_verified` 为 `false`：自检通过证明本地 MCP 进程可用，尚未验证客户端内的连接、信任或工具授权。

- Codex：检查 `codex mcp list`，在新会话中检查 MCP 工具是否可用。
- Claude Code：检查 `claude mcp list`，进入会话后用 `/mcp` 检查连接。
- Cursor / WorkBuddy / 其他宿主：在对应的 MCP 管理界面确认或启用。必要时重新打开会话。

## 3. 启动看板

版本化 Markdown 文档、记忆和搜索索引位于所选状态目录下的 `library/`。同一状态目录的不同客户端共享知识组。1.5 版工作台支持资料编辑、整理、批量导入、记忆复核和 ZIP 备份恢复。完整迁移执行证据时，还需复制状态目录的 `evidence/`。[文档库使用说明](references/knowledge-library.md) · [执行适配与证据](references/execution-tools.md)

桌面客户端第一次成功调用 Relay 工具时，会启动本机工作台并打开浏览器。例如，对 Agent 说「请调用 Relay 的 `list_sessions`，打开任务工作台」。安装、协议初始化、工具发现和 `doctor` 都不会打开浏览器。

使用同一状态目录的客户端共用一个实例，每个实例只尝试自动打开一个标签页。默认端口为 8765，占用时自动选择空闲端口。关闭了标签页，或在无桌面环境运行时，可使用工具返回的 `dashboard_url`。后台工作台连续 30 分钟没有访问会退出，下次工具调用会重新启动。

升级后重新连接 MCP。新进程会核对工作台版本，发现旧版时启动匹配版本的工作台并返回新地址。旧标签页可通过新的 `dashboard_url` 重新打开。

可在 Relay 的 MCP 环境变量中设置 `RELAY_DASHBOARD`。默认 `auto` 尝试打开浏览器，`server` 只启动本地服务并返回地址，`off` 关闭自动启动。修改后重新连接 MCP。

需要手动运行时，执行安装器输出的 `dashboard_command`。默认目录的示例如下。

Windows PowerShell：

```powershell
python "$HOME/.agents/skills/relay-mcp/server_entry.py" --dashboard --state-dir "$HOME/.agents/relay-mcp/state" --port 8765
```

macOS / Linux：

```bash
python3 "$HOME/.agents/skills/relay-mcp/server_entry.py" --dashboard --state-dir "$HOME/.agents/relay-mcp/state" --port 8765
```

手动模式下，终端显示实际网址，保持这个终端运行即可。客户端连接使用 stdio。

## 4. 单客户端创建子代理

在已连接 Relay、支持原生子代理的客户端中发送：

```text
使用 Relay 协调这次任务。先读取共享安装目录下的 SKILL.md，
再读取 references/single-client-workflow.md。

创建 execution_mode="parallel" 会话，使用宿主原生工具创建两个子代理：
一个静态分析，一个动态检查；两者完成后再创建独立验证子代理。
请实际创建子代理，不要只模拟多个角色。

先给每个步骤定义输入范围、独立报告文件、绝对写入边界和验收条件。
每个子代理使用唯一 agent_id，按角色认领、保存 claim_token、上报真实进度。
如果子代理不能访问 Relay 工具，由主 Agent 代认领和代报真实执行信息。
模型、Token 和费用未知时省略。

等待所有结果后汇总证据、未验证事项和报告路径。
若宿主没有子代理能力，明确说明，不声称已并行创建。
```

具体角色、依赖和代报规则见 [单客户端工作流](references/single-client-workflow.md)。多个客户端协作见 [多 Agent 工作流](references/multi-agent-workflow.md)。

## 5. 从 GitHub 交给 Agent 安装

将下列提示词交给当前 Agent。默认下载 `main`；需要可复现安装时，明确指定要检出的 commit 或已有发布标签。

```text
请安装 https://github.com/ice-a/fde-tools-relay-mcp-agent，用于当前 Agent 客户端。
下载后先读 INSTALL.md；只配置当前工具，使用默认 ~/.agents 共享安装。
执行统一安装器和 doctor，保留现有其他配置。
遇到同名冲突先报告差异，不自动使用 --replace。
安装后告诉我共享安装位置、配置位置和验证结果。宿主连接后调用 list_sessions，给我工作台地址。
如果需要重新打开会话才能加载 MCP，请明确说明。
连接可用后，按单客户端工作流创建子代理完成我的后续任务。
```

GitHub 只分发源码和文档。仅能阅读网页、没有执行权限的 Agent，不能代替用户安装本机 stdio MCP；云端安装运行在云端，不等于本机安装。私有仓库还需当前环境有访问权限。

## 6. 升级与解除注册

在任一已接入的 Agent 里可以直接发送以下指令。

```text
请从官方 GitHub 检查并升级本机 Relay MCP。保留我的任务和客户端配置，
告诉我原版本、安装后的版本、自检结果，以及是否需要重新连接。
```

1.3.0 起，`update_relay(mode="check")` 只比较官方 `main` 与已安装文件。`mode="apply"` 下载同一来源，使用已注册的 Python 验证新版，再更新共享包并对实际入口做 stdio 自检。输出含 Git 提交号、版本和 `restart_required`。更新保留注册配置、已有会话和自定义状态目录。遇到用户修改的文件会停止，安装后自检失败会恢复本次改动的文件。所有已连接的宿主应按返回值重连，使用后续工具调用返回的 `dashboard_url` 打开匹配版本的工作台。

**1.2.0 首次升级。** 如果 Agent 看不到 `update_relay`，让它下载新版源码，在新源码根目录运行以下命令。需要 Git 的仅是下载步骤，已有源码也可离线执行。自定义共享安装需追加原来的 `--agents-dir`。

```powershell
git clone https://github.com/ice-a/fde-tools-relay-mcp-agent.git relay-upgrade
cd relay-upgrade
python scripts/setup.py update --source .
```

**已安装 1.3.0 的命令行用法。** 在默认共享目录可以直接检查或升级，macOS / Linux 可把 `python` 替换为 `python3`。

```powershell
python "$HOME/.agents/skills/relay-mcp/scripts/setup.py" update --check
python "$HOME/.agents/skills/relay-mcp/scripts/setup.py" update
```

**更新任务进度。** 在正在执行任务的 Agent 里说「请把刚完成的工作和当前进度更新到 Relay 工作台，报告已知模型和用量，完成验收后再提交结果。」Agent 使用 `update_step_progress` 续租，提交成功结果后服务端显示 100%。子代理不能直接接入时由主 Agent 按实际里程碑代报。

只解除指定客户端注册可运行以下命令。

```powershell
python scripts/setup.py uninstall --client claude
```

解除注册仅移除仍匹配安装记录的 MCP 条目，以及未被用户改写的客户端轻量 Skill 入口。其他 server、共享 Skill、运行文件、会话和备份全部保留。Codex 仍可能发现保留的共享 Skill；该命令不表示彻底删除共享安装。安装器不提供递归清空用户目录的操作。

## 旧版兼容与状态目录

`scripts/install_mcp.py` 和 `scripts/check_env.py` 保留为旧 WorkBuddy 流程；新安装优先使用 `scripts/setup.py`，不再把 WorkBuddy 当作统一宿主。

新统一安装固定使用 `~/.agents/relay-mcp/state`，或显式 `--state-dir` / `HANDOFF_STATE_DIR`。已有安装记录时默认复用该状态目录；仍有注册客户端时拒绝切换到另一目录，以免不同客户端拆分会话。

源码直接启动和配置生成器的缺省规则：显式目录或环境变量优先；否则使用 `.agents` 状态目录；若该目录尚不存在且旧 `~/.workbuddy/relay-mcp/sessions` 已存在，则继续使用旧目录。不会自动搬迁或合并会话。要让新安装读取旧会话，显式传入旧绝对目录，且所有客户端与看板保持一致。

## 发布前检查

- 将 README 和外部安装提示中的仓库地址设为最终公开地址，使用发布标签或 commit 固定版本。
- 在干净目录运行安装、自检、重复安装和解除注册，检查原有客户端配置保留。
- 运行 `python -m unittest discover -s tests -v`。
- 不提交 `.relay`、安装记录、备份、密钥、私有配置或真实分析样本。
- 由发布者选定并添加开源协议；安装器会在分发副本中保留已有 `LICENSE` / `LICENSE.md`。
- 本地协议和 CLI 测试不等同于所有宿主的真实模型端到端测试；发布说明写明实测范围。

## 客户端文档

- [Codex MCP](https://learn.chatgpt.com/docs/extend/mcp?surface=cli)
- [Codex Skill 发现与分发](https://learn.chatgpt.com/docs/build-skills)
- [Claude Code MCP](https://code.claude.com/docs/en/mcp)
- [Claude Code Skills](https://code.claude.com/docs/en/skills)
- [Cursor MCP](https://cursor.com/docs/mcp)
