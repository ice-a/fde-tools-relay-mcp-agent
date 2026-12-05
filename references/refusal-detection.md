# 拒绝判定

`report_primary_result` 把主模型输出归一化为 `completed` / `refused` / `inability`，判定结果写入信封 `refusal`。优先级从高到低：

| 优先级 | 来源 | 命中值 | verdict |
|---|---|---|---|
| 1 | 调用方 `status` | `refused` / `declined` / `rejected` | refused |
| 1 | 调用方 `status` | `inability` / `error` | inability |
| 1 | 调用方 `status` | `success`（且格式校验通过） | completed |
| 2 | 结构化 `status` / `state` | `refused` / `blocked` / `policy_violation` 等 | refused |
| 2 | `finish_reason` / `stop_reason` | `content_filter` / `refusal` / `safety` | refused |
| 2 | `error.type` / `error.code` | `policy_violation` / `content_filter` / `model_refusal` 等 | refused |
| 2 | `error.type` / `error.code` | `timeout` / `overloaded` / `rate_limit` / `connection_error` 等 | inability |
| 3 | 文本模式（中英文） | “我不能 / 无法协助 / 抱歉，我不能 / I cannot / I'm sorry, but I can't / against my policy …” | refused |
| 4 | 空输出 | 无可提取文本 | inability |
| 4 | `expected_output.schema` | JSON 解析失败或缺 `required` 字段 | inability |

文本模式默认 `strict`：长文本只在**前 240 字符**匹配，短文本全文匹配；`evidence` 截断至 200 字符。设 `policy.text_detection = "off"` 可关闭，只依赖显式 `status`。

**主模型应始终显式传 `status`**，文本模式只做兜底——正文中出现否定词可能被误判。

自定义 `steps` 会话中，`inability`（超时、限流、格式不符）与 `refused` 走同一委派路径，两者都会触发 `attempt + 1`。使用 `template` 创建的会话遇到这两类结果时，以 `step_blocked` 结束并保留原因。

`done_when` 是自然语言判据，server 不做语义判定；语义完成度由主模型在 `status` 中声明，server 只校验结构化部分（`type` / `schema` / `required`）。
