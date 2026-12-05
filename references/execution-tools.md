# 开发与分析执行适配

Relay 1.5 提供实际工具调用和不可变产物归档。先调用 `tool_environment` 查看本机工具路径、版本及缺失项。所有执行命令由 MCP 宿主在用户授权的仓库、样本和设备上调用。

## 证据与任务关联

执行接口可选 `session_id` 和 `step_id`，两者同时提供时把产物加入步骤的 `analysis_artifacts`。接口返回 `relay:evidence:<32位ID>`，`read_evidence(artifact_id)` 读取记录和文件清单，指定 `file` 可读归档内容。文本返回 `content_encoding="utf-8"`，二进制返回 `content_encoding="base64"`。每次读取核对文件 SHA-256。任务卡和记忆的证据链接可打开归档内容，证据页提供文件下载。

产物位于状态目录 `evidence/`。记录包括来源、命令、实际退出码、运行时长、超时状态及归档文件哈希。测试失败也会生成记录，调用方应检查 `result.exit_code`、`result.timed_out` 或 `result.passed`。产物归档成功后再关联任务，中断发生在这两步之间时，可通过返回的产物 ID 重新引用。

`save_memory(status="verified")` 的 `evidence` 可包含这些产物 ID，`citations` 继续引用文档的固定版本与小节。文档库备份覆盖文档和记忆，完整迁移执行记录还需复制状态目录的 `evidence/`。

## 软件开发

| 接口 | 参数与行为 |
| --- | --- |
| `manage_worktree` | `action=create/list/remove`、`repository`。创建或清理需绝对 `path`，创建可提供 `base`、`branch`。只清理 Relay 登记且无未提交文件的目录，保留分支提交。 |
| `capture_code_diff` | `repository`、可选 `base`，归档基线与当前提交、实际补丁、状态及未跟踪文件清单。 |
| `run_tests` | `command` 为参数数组，另给 `cwd`、可选 `timeout`。记录 stdout、stderr、退出码和超时。 |

以下参数可传给 `run_tests`。

```json
{"command":["python","-m","unittest","discover","-s","tests"],"cwd":"C:/projects/example","timeout":300,"session_id":"sample-task","step_id":"verify"}
```

命令直接按参数数组启动，默认不经过 shell。单路日志最多保留 2 MiB，超过后记录 `truncated=true`。超时会终止进程。差异采集的未跟踪文件最多归档前 100 个、每个不超过 2 MiB，其余仍列出哈希和未归档状态。

## Web 分析

`import_browser_capture(path, include_bodies=false)` 接受 HAR 或浏览器导出的 HAR entry 数组。保留请求方法、脱敏 URL、状态码和时序，清除 Cookie，屏蔽 Authorization、token、secret、password 等字段。默认移除正文。`include_bodies=true` 仅保留经过字段脱敏的 JSON 正文。归档原始文件的哈希用于核对来源。

`record_javascript(path, source_url, locations?)` 保存源文件、来源 URL 和 SHA-256。`locations` 每项填写 `line`，可附 `symbol`、`parameter`、`notes`。行号必须位于实际源文件中，记录同时保存该行正文。

`replay_parser` 在离线样本上执行解析器，命令使用 `{sample}` 作为路径占位符。解析器应在 stdout 输出一份 JSON。每个样本提供预期 JSON，服务逐项比较并记录实际输出、日志和样本哈希。

```json
{"command":["python","parse.py","{sample}"],"cwd":"C:/projects/example","samples":[{"path":"C:/samples/page1.json","expected":{"next_cursor":"p2"}},{"path":"C:/samples/page2.json","expected":{"next_cursor":null}}]}
```

## 移动端分析

`inspect_mobile_sample(path, platform="android", build="")` 建立样本档案。APK 支持普通或二进制 Manifest、标准 DEX 方法签名和原生库哈希。IPA 支持 Info.plist 及随包提供的 entitlement 文件。`platform="native"` 可登记独立原生样本。`compare_mobile_samples(before, after)` 比较两个档案的成员哈希和新增、移除方法。

`run_mobile_tool` 的操作如下。

| `action` | 输入及产物 |
| --- | --- |
| `adb_devices` | 列出 ADB 设备，保存实际命令输出。 |
| `adb_logcat` | 显式提供 `device`，采集一次现有 logcat。 |
| `jadx` | 提供样本 `path`，运行 JADX 并归档生成源码 ZIP。 |
| `frida` | 提供 `device`、现有进程 `package` 和本地 `script`，执行脚本并保存脚本哈希及日志。 |
| `native_symbols` | 提供原生库 `path`，使用 readelf 生成符号表。 |
| `ios_symbols` | 提供本地 Mach-O `path`，使用兼容该格式的 nm 生成符号表。 |

已有分析输出可用 `import_mobile_artifact(path, kind, sample_artifact, description?)` 关联样本。类型包括 `manifest`、`jadx`、`frida`、`adb_log`、`native_symbols`、`ios_plist`、`ios_entitlements`、`ios_log`。例如符号化崩溃日志可以作为 `ios_log` 保存。

单个归档文件最多 32 MiB。JADX 输出超出归档上限时返回 `output_complete=false`。实际设备调用依赖本机已安装工具与连接设备，缺失时返回具体错误。原生符号提取需要对应平台工具，设备访问不会由网页管理接口触发。
