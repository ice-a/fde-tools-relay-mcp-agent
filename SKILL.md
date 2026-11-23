---
name: relay-mcp
display_name_zh: 主备模型步骤交接
display_name_en: Model Handoff
description: "面向 coding 任务的主模型/本地小模型步骤化交接。当主模型对某一步拒绝或无法继续时，把该步最小输入委派给本地无审查小模型，只回传该步输入/输出/状态，支持重复委派直到完成或显式终止。适用于逆向分析、安全研究、需要本地模型接手的编码步骤。触发词：步骤交接、委派小模型、模型拒绝接手、model handoff、本地模型接手这一步。"
version: v1.0.0
---

# 主备模型步骤交接

MCP server 实现位于本目录的 `handoff_mcp/`，以 stdio 方式接入（见同目录 `mcp.json.example`）。

## 何时使用

- coding 任务可以拆成多个独立步骤，且其中某些步骤主模型可能拒绝执行（逆向、漏洞分析、敏感数据处理等）。
- 用户明确要求"这一步交给本地模型""主模型不做的步骤用小模型接手"。
- 需要可审计的拒绝/委派记录与明确终止条件。

不适用：单步即可完成的简单改动；无需模型能力切换的任务。

## 执行流程（必须按顺序）

1. **拆步骤**：每个 step 只含一个原子目标，`depends_on` 只能引用前序步骤 id。不要在其他步骤的 payload 里夹带无关内容。
2. `start_session(task, steps, policy?)`：注册会话，取回 `next_step`。
3. 执行当前 `next_step`：
   - 能完成 → `report_primary_result(..., result, status="success")`。
   - 被拒绝 / 无法继续 → `report_primary_result(..., result, status="refused"|"inability", reason="...")`。server 会自动委派本地小模型。
4. 收到 `status="delegated"` 的信封后：
   - 认可结果 → `review_handoff(..., decision="accept")`。
   - 不认可或再次拒绝 → `review_handoff(..., decision="retry", feedback="具体补充要求")`。server 对同一步发起下一轮委派。
5. `get_next_step` 推进到下一步，重复 3–4。
6. 遇到 `next_action="stop"` 或 `terminal_reason` 非 null：按终止原因向用户说明，**不得继续委派**。

## 关键约束

- 只把信封里的当前步 `input` 当作这一步的工作上下文；不要用其他步骤内容污染委派。
- `status` 必须显式传，文本拒绝识别只是兜底。
- `terminal_reason` 是唯一终止权威；不要自行判断"差不多了"就绕过 review。
- 需要用户中止时调用 `abort_session`，不要靠不回复来结束。
- 向用户展示委派结果时，说明 `actor`、`attempt` 与 `refusal.reason`，便于审计。

## 终止原因速查

`step_completed` / `max_attempts_reached` / `wall_time_exceeded` / `token_budget_exceeded` / `backup_unavailable` / `backup_refused` / `user_abort`。

完整契约见同目录 `README.md` 与 `handoff_mcp/contracts.py::TOOL_DEFINITIONS`。
