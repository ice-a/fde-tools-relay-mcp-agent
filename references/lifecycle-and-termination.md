# 循环与终止

## 状态转移

```
pending → awaiting_primary
  ├─ 判定 completed → completed → 下一步
  └─ 判定 refused / inability → 委派 backup（attempt+1）
        ├─ backup 完成 → delegated → review_handoff(accept) → completed
        ├─ backup 失败 → awaiting_primary + next_action=retry_delegate
        └─ 主模型 review_handoff(retry) → 对同一步再次委派
```

委派只在两种事件上触发：主模型拒绝本步（`report_primary_result` 判定为 refused / inability）、主模型审阅时选择 `retry`。主模型 `accept` 后本步结束，推进下一步。

## 终止原因

| 终止原因 | 触发条件 | 会话状态 |
|---|---|---|
| `step_completed` | 所有步骤 completed | completed |
| `max_attempts_reached` | 同一步委派次数达到 `max_attempts`（默认 3） | failed |
| `wall_time_exceeded` | 会话耗时超过 `max_wall_time_ms`（默认 600000） | failed |
| `token_budget_exceeded` | 累计 token 超过 `max_tokens_budget`（默认 100000） | failed |
| `backup_unavailable` | 小模型连续失败达到 `max_backup_failures`（默认 2） | failed |
| `backup_refused` | 小模型也拒绝且 `stop_on_backup_refusal=true`（默认） | failed |
| `invalid_step_contract` | 步骤契约非法（在入口即拒绝，不建会话） | — |
| `user_abort` | 调用 `abort_session` | aborted |

终止后所有步骤 `next_action=stop`，不再发起任何委派。`terminal_reason` 是唯一终止权威，主模型不得自行绕过。

## 策略字段

在 `start_session.policy` 中逐字段覆盖，未知字段直接报错：

| 字段 | 默认 | 说明 |
|---|---|---|
| `max_attempts` | 3 | 同一未完步骤最多委派几次 |
| `max_wall_time_ms` | 600000 | 会话总时限 |
| `max_step_time_ms` | 180000 | 单步时限 |
| `max_tokens_budget` | 100000 | 会话累计 token 预算（估算） |
| `max_backup_failures` | 2 | 小模型连续不可用次数 |
| `stop_on_backup_refusal` | true | 小模型也拒绝时立即终止 |
| `text_detection` | strict | strict / off |
| `allow_partial_output` | false | 小模型未满足 done_when 时是否算完成 |
