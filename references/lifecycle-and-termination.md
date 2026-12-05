# 循环与终止

## 状态转移

使用 `template` 创建的会话在步骤无法完成时进入 `paused`，信封保留 `pause_reason`，`terminal_reason` 为空。调用 `resume_session` 补充输入后可续跑。以下委派流程适用于自定义 `steps` 会话。

```
pending → awaiting_primary
  ├─ 判定 completed → completed → 下一步
  └─ 判定 refused / inability → 委派 backup（attempt+1）
        ├─ backup 完成 → delegated → review_handoff(accept) → completed
        ├─ backup 失败 → awaiting_primary + next_action=retry_delegate
        └─ 主模型 review_handoff(retry) → 对同一步再次委派
```

委派在三种事件上触发：

1. **主动委派**：用户或技能明确要求本地模型接手 → `delegate_step`，对 `pending` / `awaiting_primary` 步骤直接委派，不经过主模型尝试与拒绝判定。
2. **拒绝后委派**：`report_primary_result` 判定为 refused / inability。
3. **审阅重试**：主模型 `review_handoff(retry)`，对同一步发起下一轮委派。

三种入口都计入 `attempt`、受同一组终止条件约束；委派完成后都必须经 `review_handoff(accept|retry)` 才能推进下一步。主模型 `accept` 后本步结束。

## 终止原因

| 终止原因 | 触发条件 | 会话状态 |
|---|---|---|
| `step_completed` | 所有步骤 completed | completed |
| `step_blocked` | 旧版模板的阻塞记录，可通过恢复接口续跑 | failed |
| `max_attempts_reached` | 同一步委派次数达到 `max_attempts`（默认 3） | failed |
| `wall_time_exceeded` | 会话耗时超过 `max_wall_time_ms`，模板或并行会话默认 14400000，自定义顺序会话默认 600000 | failed |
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
| `max_wall_time_ms` | 模板或并行 14400000，自定义顺序 600000 | 会话总时限，单位毫秒 |
| `max_step_time_ms` | 180000 | 单步时限 |
| `max_tokens_budget` | 100000 | 会话累计 token 预算（估算） |
| `max_backup_failures` | 2 | 小模型连续不可用次数 |
| `stop_on_backup_refusal` | true | 小模型也拒绝时立即终止 |
| `text_detection` | strict | strict / off |
| `allow_partial_output` | false | 小模型未满足 done_when 时是否算完成 |
