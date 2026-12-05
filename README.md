# relay-mcp

**[项目介绍与交互式安装指南](https://ice-a.github.io/fde-tools-relay-mcp-agent/)** · [工作台在线演示](https://ice-a.github.io/fde-tools-relay-mcp-agent/demo/) · [GitHub 仓库](https://github.com/ice-a/fde-tools-relay-mcp-agent) · [完整安装文档](INSTALL.md)

面向逆向分析与协同开发的本地多 agent 任务板和 MCP 服务。Codex、Claude Code 及其他 stdio MCP 客户端可通过同一状态目录共享任务：按角色和依赖认领工作、更新进度、记录模型与已知用量。Python 3.10+，无第三方运行依赖。

协调 agent 拆分任务，各工具中的 agent 领取自己的步骤并提交产物；服务端持有权威状态。保留旧版串行步骤交接和 OpenAI-compatible 备选模型能力。服务不自动启动外部客户端或读取它们的私有会话历史。

## 分组文档库与任务模板

将资料保存到「项目 / 分组」。Relay 可以把单篇网页正文或已有 Markdown 保存为有版本的文档。宿主 Agent 可从选定分组提炼经验，为每条记忆引用具体版本和小节。下次新开会话，仍可按同一分组检索。

给已连接的 Agent 发送以下任一指令即可开始。

- 「把这个链接存到『商城 / Web 分析』，保留代码和表格。从分页小节提炼一条有出处的记忆。」
- 「在『商城 / Web 分析』里查之前怎么处理分页，给我记忆引用的原文章节和版本。」
- 「使用软件开发模板跟踪这个缺陷，在当前项目里找历史记录，完成后归档改动和测试结果。」

软件开发、Web 分析和移动端分析共用本机知识库。工作台支持导入、编辑、移动、归档、Markdown 阅读、版本比较、批量重试、公共组选择、记忆合并与冲突复核，以及 ZIP 导出和备份恢复。文档移动后，旧任务仍能读取原版本。[文档库使用说明](references/knowledge-library.md)

文档和记忆保留每个版本的保存时间与正文哈希。来源小节改变后，相关记忆标记为待复核，新任务默认检索仍然有效的记忆。

领域模板的默认总时限为 4 小时，调用方可通过 `policy.max_wall_time_ms` 调整。

任务遇到阻塞会暂停。通过 `resume_session` 补充输入后续跑未完成步骤，保留完成记录并更新认领凭证。软件开发适配可创建和清理 worktree、采集代码差异、运行测试并记录退出码。Web 适配可导入脱敏 HAR、保存 JavaScript 来源和参数定位、重放样本检查解析结果。移动端适配可建立 APK / IPA 档案，解析 Manifest、DEX 方法和 plist，调用已安装的 ADB、JADX、Frida 或符号工具并归档证据。[执行适配与证据](references/execution-tools.md)

静态导入、资料库和任务服务使用 Python 标准库。动态页面提取需要 Playwright 及 Chromium，文字型 PDF 提取需要 pypdf 或 pdftotext。`import_capabilities` 和 `tool_environment` 返回本机可用工具及实际版本。

## 快速开始：安装到 .agents

在已下载的仓库根目录执行。Python 3.10+，无第三方运行依赖：

```powershell
# 选择当前使用的客户端；也可重复 --client 安装到多个工具
python scripts/setup.py install --client claude
python scripts/setup.py doctor --client claude

# Codex（需要已安装 codex CLI）
python scripts/setup.py install --client codex
python scripts/setup.py doctor --client codex
```

共享包默认安装到 `~/.agents/skills/relay-mcp`，状态数据位于 `~/.agents/relay-mcp/state`。安装器使用实际 Python/入口的绝对路径，保留其他客户端配置。Claude、Cursor、WorkBuddy 的 Skill 目录只增加指向共享包的轻量入口。

支持 `--client codex|claude|cursor|workbuddy|generic`。`generic` 生成通用 MCP 配置供其他宿主导入，不自动注册未知工具。完整安装、冲突处理、升级、解除注册及给 Agent 的 GitHub 安装提示见 **[INSTALL.md](INSTALL.md)**。

安装后在宿主中确认 MCP 已连接；必要时重新打开会话。`doctor` 验证实际安装入口的独立 stdio 协议，不等同于宿主连接或真实模型任务已通过。

**打开工作台。** 对已连接的 Agent 说「请调用 Relay 的 `list_sessions`，打开我的任务工作台。」首次成功调用工具会启动本地服务并在桌面打开浏览器。同一状态目录的多个客户端共用一个工作台。若浏览器没有弹出，打开工具返回的 `dashboard_url`。安装和 `doctor` 均不会弹窗。

**让 AI 上报进度。** 例如「用 Relay 跟踪这次代码检查。每完成一个里程碑，把负责人、进度、实际模型和已知用量更新到工作台，最后提交验证结果。」工作台每两秒刷新变化的内容。未提供的 Token 和费用显示为“未上报”。

**让 AI 升级软件。** 对 Agent 说「请从官方 GitHub 检查并升级本机 Relay MCP，保留我的任务和配置，告诉我升级前后的版本。」1.3.0 起可调用 `update_relay`。1.2.0 首次升级时，从新下载的官方源码运行 `python scripts/setup.py update --source .`。升级后重新连接 Relay。离线更新、手动启动及无桌面选项见 [安装指南](INSTALL.md)。

### 一个客户端创建多个子代理

向已接入 Relay 的主 Agent 发送：

```text
使用 relay-mcp 协调当前任务。读取共享 SKILL.md 和
references/single-client-workflow.md，创建 parallel 会话。
通过宿主原生工具并行创建静态分析和动态检查子代理，
两项完成后再创建独立验证子代理，最后汇总证据。
每个子代理使用唯一 agent_id、独立报告路径和明确写入边界，
按实际执行情况上报进度；无法访问 MCP 时由主 Agent 代报。
模型、Token、费用未知时省略。请实际创建子代理，不模拟角色。
```

多工具中的 worker 也可加入同一会话。真实子代理由宿主创建，Relay 提供共享队列与看板；没有宿主用量数据时不会推测账单。

源码运行、只生成配置和无付费模型演示仍可使用：

```powershell
python scripts/client_config.py --client generic
python scripts/demo_dashboard.py --state-dir .relay/demo --port 8766
```

演示数据完全合成，与真实会话隔离。完整 API 见 [references/collaboration-api.md](references/collaboration-api.md)，角色边界见 [AGENTS.md](AGENTS.md)。

## 它解决什么

把工作拆成可验证步骤，避免不同工具中的 agent 重复领取或同时写入同一声明范围。多个独立 stdio 进程使用 OS 文件锁协作；认领受依赖、角色、预指定 owner 和写入范围约束，具有可续租租约和防止旧认领提交的 claim_token。边界是协作约定，实际文件访问由宿主工具的权限控制。请在用户授权的目标和环境内使用。

## 客户端接入与分发

| 客户端 | 安装方式 | 共享能力 |
|---|---|---|
| Codex | `python scripts/setup.py install --client codex` | `.agents` Skill + 本地 stdio MCP |
| Claude Code | `python scripts/setup.py install --client claude` | 共享 Skill 的轻量入口 + 用户级 MCP |
| Cursor | `python scripts/setup.py install --client cursor` | 共享 Skill 的轻量入口 + JSON MCP |
| WorkBuddy | `python scripts/setup.py install --client workbuddy` | 共享 Skill 的轻量入口 + JSON MCP |
| 其他工具 | `python scripts/setup.py install --client generic` | 通用 JSON；按宿主要求导入并读取共享 Skill |

GitHub 分发使用源码和 [INSTALL.md](INSTALL.md)。用户可让具备终端和配置权限的 Agent 下载指定发布标签，执行安装、自检并报告结果。仅阅读 GitHub 页面不等于已安装；是否支持原生子代理由宿主决定。

旧 `scripts/install_mcp.py` / `scripts/check_env.py` 保留 WorkBuddy 兼容。新统一安装不依赖 WorkBuddy；不会自动搬迁旧会话。旧目录接入和状态选择规则见 [本机环境说明](references/local-mcp-environment.md)。

## 目录结构

```
relay-mcp/
├── README.md
├── INSTALL.md                    GitHub 安装、共享目录、验证和卸载
├── docs/                         GitHub Pages 项目介绍与交互式使用指南
├── AGENTS.md                     仓库级多 agent 开发边界
├── CLAUDE.md                     Claude Code 项目指引
├── SKILL.md                      技能入口：触发条件、路由、执行流程
├── server_entry.py               全局 MCP 入口（不依赖 cwd）
├── mcp.json.example
├── agents/openai.yaml            Codex agent 适配
├── references/
│   ├── interface-contract.md     步骤边界、工具、信封、时序
│   ├── refusal-detection.md      拒绝判定规则
│   ├── lifecycle-and-termination.md  循环、终止、策略
│   ├── local-mcp-environment.md  安装、全局配置、隐私边界
│   ├── collaboration-api.md     认领/进度/用量与跨工具接入
│   ├── development-boundaries.md 项目开发者模块边界
│   ├── multi-agent-workflow.md   逆向任务分工与交接方案
│   └── single-client-workflow.md 单客户端原生子代理与主 Agent 代报
├── scripts/
│   ├── setup.py                  共享安装、升级、独立 stdio 自检和解除注册
│   ├── install_mcp.py            旧 WorkBuddy 安装兼容
│   ├── check_env.py              环境自检
│   ├── client_config.py          Codex / Claude / Cursor 配置生成
│   └── demo_dashboard.py         独立演示数据与任务板
├── handoff_mcp/                  server 实现（零第三方依赖）
│   ├── dashboard.py              本地任务与资料管理 HTTP 界面
│   ├── locking.py                跨进程状态锁
│   ├── paths.py                  共享状态目录与旧目录兼容
│   └── web/                      离线 HTML / CSS / JS 界面
└── tests/                        步骤交接、并发协作与 HTTP 测试
```

## 核心契约速览

50 个 MCP 工具覆盖任务协作、资料管理、批量提取和开发分析工具接入。`tools/list` 返回输入与输出字段，定义位于 `handoff_mcp/contracts.py::TOOL_DEFINITIONS`。默认 `sequential` 兼容已有流程，`parallel` 使用任务认领接口。[接口契约](references/interface-contract.md) · [协作 API](references/collaboration-api.md)

触发委派有三条路径：用户/技能主动调用 `delegate_step`、主模型结果被判为 refused / inability、主模型审阅时选择 `retry`。三者都计入 `attempt`、受同一终止条件约束，且都必须经 `review_handoff` 审阅。

单步回传信封只含当前步骤的 `input` / `output` / `status`，外加 `attempt`、`next_action`、`terminal_reason` 与仅状态的 `progress`。拒绝判定优先级：显式 `status` → 结构化 `finish_reason`/`error.type` → 中英文文本兜底 → 空输出/schema 判 `inability`。

终止原因：`step_completed`、`max_attempts_reached`、`wall_time_exceeded`、`token_budget_exceeded`、`backup_unavailable`、`backup_refused`、`user_abort`。终止后不再委派。

细节见 `references/interface-contract.md`、`references/refusal-detection.md`、`references/lifecycle-and-termination.md`。

## 安全与限制

- 私人端口、profile 路径、API key 不进仓库；本机改动写 `*.local.md` / `*.local.json`（已 gitignore）。密钥不进入命令行历史，需要鉴权时在本机 `mcp.json` 中手填。
- 发往小模型的 system prompt 禁止输出思维链；user 消息仅为 `scoped_input` 的 JSON。
- `abort_session` 标记 `destructiveHint: true`，客户端应保留人工确认。
- 服务端无鉴权，默认假定本地 stdio 与本地模型服务；不要暴露到公网。
- 用量来自客户端主动上报或备选模型接口的 `usage`，未知的字段留空；旧会话预算计数仍从已记录调用用量累计。费用必须由客户端提供币种与实际累计数，不读取订阅账单。
- 状态目录仅用于同机可信客户端；不支持网络共享盘或跨机器调度。备选模型调用同步持有写锁，其他写入遇到“目录正忙”可稍后重试。
- 文本拒绝识别可能误判含否定词的正常输出，敏感场景关闭文本模式并显式传 `status`。

## 测试

```
python -m unittest discover -s tests -v
```

测试覆盖步骤交接、暂停恢复、stdio 生命周期、并发认领、文档历史引用、公共组隔离、备份校验、检索评测、批量导入和执行证据。浏览器测试覆盖管理操作、分页、版本、任务跳转和同源写入校验。安装测试在隔离目录中验证配置保留和安装副本的实际 stdio 自检。

GitHub CI 配置 Windows / Linux、Python 3.10 / 3.12 测试矩阵，并安装 Playwright Chromium 和 pypdf 运行浏览器及提取用例。设置 `RELAY_BROWSER_TESTS=1` 后可在本机运行同一套可选检查，CI 实际结果以工作流运行记录为准。
