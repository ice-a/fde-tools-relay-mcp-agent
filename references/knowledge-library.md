# 分组文档库和跨会话记忆

从链接、已有 Markdown 或任务报告建立资料库。一个项目可包含多个分组，任务可选择其中一组或多组。工具的完整参数由 `tools/list` 返回。[接口契约](interface-contract.md)

## 第一次使用

在已连接的宿主中说「把这个文档链接存到『商城 / Web 分析』，提炼分页规则并附出处」。宿主 Agent 依次执行以下操作。

1. 调用 `import_document`，传入 `project`、`group` 和 `url`。已有 Markdown 可直接传 `markdown` 和 `title`。导入时自动建组，也可用 `create_knowledge_group` 预建空组，用 `list_knowledge_groups` 查看组名。
2. 使用返回的 `document_id` 和整数 `version` 调用 `read_document`。从 `sections` 选择需要的小节，按原样传给 `section` 可只读该节。省略版本会读当前版本。
3. 对照一篇或多篇资料，总结问题、适用条件、做法和验证方法。调用 `save_memory` 保存为 Markdown，填写目标组与 `citations`。每个引用包含 `document_id`、`version` 和可选 `section`。默认引用同项目资料，引用跨项目公共资料时同时传入 `public_groups`。
4. 在新会话调用 `search_knowledge`，传入同一个 `project`、选定的 `groups` 和关键词。返回条目含 `snippet` 和固定版本的 `artifact`。用 `read_memory` 打开经验和出处，再按需展开原文。空查询用于浏览指定分组。

每次检索默认返回最多 20 条，`limit` 可设为 1–100。返回的 `next_offset` 非空时，将其作为下一次的 `offset`，并保持其他查询参数一致，直到返回 `null`。分页在过滤不可用记忆后计数。每页读取当前资料，新资料入库或状态改变后可从第一页重新浏览。工作台提供「上一页」和「下一页」，阅读资料后可返回原页。

以下两组参数可直接用于验证跨会话检索。先调用 `import_document`。

```json
{"project":"商城","group":"Web 分析","source_key":"catalog-pagination","title":"目录接口","markdown":"# 目录接口\n\n## 分页\n响应里的 next_cursor 为空时结束。"}
```

新会话调用 `search_knowledge`。

```json
{"project":"商城","groups":["Web 分析"],"query":"分页","kind":"document"}
```

## 导入、版本与修订

链接模式适用于可直接访问的公网 HTTP(S) HTML、Markdown、纯文本及文字型 PDF。批量动态网页使用 `start_import(renderer="dynamic")`，需要 Playwright 和 Chromium。提取器使用匿名浏览器，只发 GET 请求。需要登录的资料可以导入用户提供的 HTML 或 Markdown。PDF 需安装 pypdf 或 pdftotext，扫描件需先 OCR。页面上的文字作为参考资料处理。

同组同一来源的正文、标题和最终来源 URL 均相同时，重复导入复用已有版本。其中任一项变化会产生新版本。链接默认按提交的 URL 识别，粘贴 Markdown 默认按标题识别。希望改标题后继续沿用同一份资料时，从首次导入起指定相同的 `source_key`。抓取或提取失败时可继续打开上次成功保存的版本。

每个快照包含版本保存时间 `created_at` 和完整正文的 `sha256`，可用于核对历史资料。组列表中的数量按文档或记忆条目计算，同一条目的多个版本计为一条。

| 记忆状态 | 保存依据 | 默认搜索 |
| --- | --- | --- |
| `draft` | 推断或尚待补证的记录 | 隐藏 |
| `documented` | 至少一份可定位的文档版本 | 可见 |
| `verified` | 文档引用加 `evidence` 中的测试或观察记录 | 可见 |
| `archived` | 用户已撤回或归档 | 隐藏 |

被引用的小节变化时，记忆的 `stale` 为真，默认检索会过滤它。引用整篇时按整篇内容判断。查历史或复核可开启 `include_inactive`。修订时先读现有记忆，将内容、引用、`memory_id` 和所读的 `expected_version` 传给 `save_memory`。并发修订发生冲突时，重新读取后合并。草稿和归档不会覆盖历史版本。

## 三种任务模板

调用 `list_task_templates` 可查看每种模板的步骤、验收条件和可用字段。调用 `start_session` 传 `template`、`task` 和 `project`，可额外指定 `groups` 覆盖默认分组。`template` 和自定义 `steps` 二选一，`context` 用于模板参数。模板以查阅历史开始，以归档报告结束。要让多客户端认领这些步骤，可加 `execution_mode="parallel"`。

| 模板 | 默认分组 | 可提供的 `context` |
| --- | --- | --- |
| `software-development` | 软件开发 | `repository`、`base_commit`、`worktree`、`test_command` |
| `web-analysis` | Web 分析 | `samples`、`parser`、`javascript_version`、`runtime`、`test_command` |
| `mobile-analysis` | 移动端分析 | `platform`、`builds`、`samples`、`tool_versions`、`test_command` |

`samples` 和 `builds` 接受字符串数组，可填授权本地样本、构建 ID、哈希或报告路径。其他字段接收字符串。`worktree` 填执行目录的绝对路径。宿主可调用执行适配完成测试和分析。模板遇到阻塞会暂停，通过 `resume_session` 补充资料后续跑。

模板会话默认总时限为 4 小时，可通过 `policy.max_wall_time_ms` 设置所需时长，单位为毫秒。时限从会话创建开始计算，扣除暂停时长。

```json
{"task":"核对两个版本的分页结果","template":"web-analysis","project":"商城","groups":["Web 分析","接口资料"],"context":{"samples":["fixtures/page-v1.json","fixtures/page-v2.json"],"parser":"src/catalog.py","test_command":"python -m unittest tests.test_catalog"}}
```

步骤完成时，将实际使用或产生的快照 `artifact` 原样写入 `report_primary_result.result.artifacts`。同一任务也可继续使用普通文件路径。工作台的「文档库」可查看来源、历史版本、差异及引用该版本的任务。

## 管理、共享与复核

工作台「文档库」提供导入、编辑、移动、归档、组改名和备份恢复。Markdown 渲染使用安全 DOM，原文 HTML 作为文字呈现。`update_document` 需要 `document_id` 和 `expected_version`，可改正文、标题、分组及 `archived`。移动和组改名会保留条目 ID、原版本路径及任务引用。

通过 `set_group_visibility(project, group, public=true)` 公开知识组。跨项目检索、记忆引用和任务模板必须显式传入 `public_groups`。这是一项本机资料选择约定，所选状态目录仍面向可信客户端。

`save_memory.applicability` 可包含 `technologies`、`versions` 和 `prerequisites` 三个字符串数组。Agent 召回后应核对这些适用条件。`aliases` 记录条目的其他名称，`set_search_aliases` 设置项目同义词。搜索同时支持原词、中文拆词和同义概念匹配。

`merge_memories` 接受同组记忆 ID、对应预期版本、合并标题和正文，创建新记忆并归档来源记忆。来源存在冲突时先用 `review_memory_conflict(resolved=true)` 记录复核结果，适用条件不一致时填写合并后的 `applicability`。`library_review_queue` 列出引用变化、共享范围变更、来源归档或仍有冲突的记忆。默认召回过滤这些待复核条目。

## 批量导入与刷新

`start_import(project, group, urls=[...])` 导入链接列表，`directory` 可用于宿主选定的本地目录。每批最多 200 项，单文档最多 2 MiB。支持 Markdown、文本、HTML 和文字型 PDF。`recursive` 默认开启，目录外符号链接不会被读取。

批次按条保存状态。`read_import_job` 查看结果，`retry_import(job_id, item_ids?)` 只处理失败或中断项。执行期间可由另一个客户端查询批次。进程中断后重试可接续已落盘记录。`refresh_document(document_id, expected_version, renderer?)` 更新来源，成功后保持同一文档 ID，并使相关记忆进入待复核状态。网页入口只处理 URL 导入和刷新，本地目录由 MCP 宿主提供。

## 导出与恢复

`export_group(project, group, destination)` 导出所选组及引用所需的文档历史。`backup_library(destination, project?, groups?)` 保存 ZIP、Markdown 历史、分组配置及哈希清单。单包最多 64 MiB，可按组拆分。目标必须是新文件名。

`restore_library(archive_path)` 默认只校验。检查通过后传 `dry_run=false` 恢复。校验覆盖路径、哈希、引用完整性和现有版本冲突，冲突时整批拒绝写入。相同备份可重复恢复。网页支持下载备份和上传 ZIP 校验恢复，网页单包限制为 24 MiB，较大备份通过 MCP 接口处理。

## 本机数据位置

数据位于所选 `HANDOFF_STATE_DIR` 下的 `library/`。各宿主可共用同一绝对状态目录。Markdown 和分组记录是备份时应保留的资料，`index.sqlite3` 可从这些文件重建。需要修改正文或记忆时，使用导入或修订接口生成新版本，旧任务的引用会继续指向原版本。
