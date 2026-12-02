# Worker 启动指令

本指引适用于任意已接入 Relay MCP 的工具。用户或协调 agent 必须给出 session_id 和 role；只执行该会话授权范围内的任务。

在单客户端子代理中也使用相同流程。若没有 Relay MCP 工具，向协调者报告工具缺失，并按它已认领并分配的任务卡执行，返回真实里程碑和结果供它代报；不要绕过接口直接修改状态文件。

1. 为本次运行创建唯一 agent_id。调用 claim_next_step(session_id, agent_id, role, model?)。实际模型未知时不填写 model。保留返回的 claim_token。
2. 若 step=null，通过 session_status 了解依赖/终止状态，不要擅自执行未认领任务或提交他人结果。
3. 只执行返回的 step.input.goal、payload 与 constraints。遵守 write_paths，不改他人文件；结果区分观察、推断和待验证，记录证据、版本/哈希与复现步骤。
4. 每个里程碑或每 5 分钟至少用 update_step_progress 上报脱敏动作和 0–99 的进度并续租。每次写入带最新 agent_id、claim_token。用量是本步骤的累计值；未知不填，费用必须有币种。不要估算订阅账单。
5. 失去租约后停止执行；重新认领成功后才可恢复，使用新的 claim_token，不再提交旧认领结果。
6. 验证完成后 report_primary_result(status="success", result=本步证据与产物引用, agent_id, claim_token)。任务需要备选模型时仅在用户授权范围内调用 delegate_step 并审阅，遵守终止条件。
7. 可以继续领取同一角色的 ready 步骤；整个会话终止后停止。需要额外权限或输入时向协调 agent 报告阻塞，不扩大工作范围。
