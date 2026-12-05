"""状态机层：步骤调度、拒绝后委派、回传裁剪、循环与显式终止。

设计约束：
- server 持有唯一权威状态；主模型只提交"本步结果"与"审阅决定"。
- 任何返回给主模型的信封都经过 _envelope 裁剪，只含当前步骤的 input/output/status。
- 委派只在两种事件上触发：主模型拒绝本步、主模型审阅时选择 retry。
"""

from __future__ import annotations

import json
import math
import os
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .adapters import BackupAdapter, BackupModelError
from .contracts import (
    SNAPSHOT_ARTIFACT_RE,
    normalize_policy,
    progress_summary,
    scoped_input,
    validate_steps,
)
from .refusal import VERDICT_COMPLETED, classify
from .locking import StateLock

_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class HandoffError(ValueError):
    """业务层错误：会话不存在、步骤状态不允许等。"""


class SessionNotFoundError(HandoffError):
    pass


class InvalidStepStateError(HandoffError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _normalize_output(result: Any, expected: dict[str, Any] | None) -> dict[str, Any]:
    """把主模型结果规范化为信封里的 output 字段。"""
    fmt = (expected or {}).get("type", "text")
    if isinstance(result, str):
        content = result
        artifacts: list[str] = []
    elif isinstance(result, dict):
        content = ""
        for key in ("content", "text", "output", "answer", "message"):
            value = result.get(key)
            if isinstance(value, str) and value:
                content = value
                break
        if not content:
            content = json.dumps(result, ensure_ascii=False)
        raw_artifacts = result.get("artifacts")
        artifacts = [str(a) for a in raw_artifacts] if isinstance(raw_artifacts, list) else []
    else:
        content = json.dumps(result, ensure_ascii=False) if result is not None else ""
        artifacts = []
    return {"content": content, "format": fmt, "artifacts": artifacts}


class HandoffEngine:
    """线程安全、可持久化的步骤交接状态机。"""

    def __init__(self, adapter: BackupAdapter, state_dir: Path | str | None = None) -> None:
        self.adapter = adapter
        if state_dir is None:
            from .paths import default_state_dir

            state_dir = default_state_dir()
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self._lock = StateLock(self.state_dir)

    # ---------- 持久化 ----------

    def _path(self, session_id: str) -> Path:
        if not _SESSION_ID_RE.fullmatch(session_id):
            raise HandoffError("session_id 只能是 1-64 位字母、数字、下划线或连字符")
        return self.state_dir / f"{session_id}.json"

    def _load(self, session_id: str) -> dict[str, Any]:
        path = self._path(session_id)
        if not path.exists():
            raise SessionNotFoundError(f"会话不存在: {session_id}")
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise HandoffError(f"会话状态读取失败: {exc}") from exc

    def _save(self, session: dict[str, Any]) -> None:
        session["updated_at"] = _now()
        path = self._path(session["session_id"])
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(session, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        tmp.replace(path)

    # ---------- 内部工具 ----------

    def _require_active(self, session: dict[str, Any]) -> None:
        if session["state"] != "running":
            raise InvalidStepStateError(
                f"会话已终止（state={session['state']}, reason={session['terminal_reason']}）"
            )

    def _find_step(self, session: dict[str, Any], step_id: str) -> dict[str, Any]:
        for step in session["steps"]:
            if step["id"] == step_id:
                return step
        raise HandoffError(f"会话 {session['session_id']} 中不存在步骤: {step_id}")

    def _envelope(self, session: dict[str, Any], step: dict[str, Any]) -> dict[str, Any]:
        """唯一出队口：确保只回传当前步骤的输入、输出与状态。"""
        policy = session["policy"]
        return {
            "session_id": session["session_id"],
            "state": session["state"],
            "pause_reason": session.get("pause_reason"),
            **({"knowledge": session["knowledge"]} if "knowledge" in session else {}),
            "step_id": step["id"],
            "index": step["index"],
            "status": step["status"],
            "role": step.get("role"),
            "owner": step.get("owner"),
            "model": step.get("model"),
            "progress_percent": 100 if step["status"] == "completed" else step.get("progress_percent", 0),
            "progress_message": step.get("progress_message"),
            "updated_at": step.get("updated_at"),
            "usage": step.get("usage", {}),
            "lease_expires_at": step.get("lease_expires_at"),
            "claim_token": step.get("claim_token"),
            "actor": step["actor"],
            "attempt": step["attempt"],
            "max_attempts": policy["max_attempts"],
            "remaining_attempts": max(0, policy["max_attempts"] - step["attempt"]),
            "input": scoped_input(step),
            "output": step["output"],
            "refusal": step["refusal"],
            "next_action": step["next_action"],
            "terminal_reason": session["terminal_reason"],
            "elapsed_ms": step["elapsed_ms"],
            "history": step.get("history", []),
            "analysis_artifacts": step.get("analysis_artifacts", []),
            "progress": progress_summary(session["steps"]),
        }

    def _next_actionable_step(self, session: dict[str, Any]) -> dict[str, Any] | None:
        # 已委派但未审阅的步骤优先，迫使主模型明确 accept 或 retry
        for status in ("delegated", "awaiting_primary"):
            for step in session["steps"]:
                if step["status"] == status:
                    return step
        for step in session["steps"]:
            if step["status"] == "pending":
                completed = {s["id"] for s in session["steps"] if s["status"] == "completed"}
                if not set(step["input"].get("depends_on", [])).issubset(completed):
                    continue
                step["status"] = "awaiting_primary"
                step["next_action"] = "continue"
                return step
        return None

    def _terminate(self, session: dict[str, Any], reason: str) -> None:
        """统一终止入口。终止后所有步骤 next_action=stop，不再委派。"""
        session["terminal_reason"] = reason
        if reason == "step_completed":
            session["state"] = "completed"
        elif reason == "user_abort":
            session["state"] = "aborted"
        else:
            session["state"] = "failed"
        for step in session["steps"]:
            if step["status"] in ("pending", "awaiting_primary", "delegated"):
                step["status"] = "aborted" if reason == "user_abort" else "failed"
            step["next_action"] = "stop"

    def _maybe_complete_session(self, session: dict[str, Any]) -> None:
        if all(step["status"] == "completed" for step in session["steps"]):
            self._terminate(session, "step_completed")

    def _check_budget(self, session: dict[str, Any]) -> bool:
        """检查会话级预算；命中则终止并返回 True。"""
        policy = session["policy"]
        elapsed_ms = int((time.time() - session["started_ts"]) * 1000)
        if elapsed_ms > policy["max_wall_time_ms"]:
            self._terminate(session, "wall_time_exceeded")
            return True
        if session["tokens_used"] > policy["max_tokens_budget"]:
            self._terminate(session, "token_budget_exceeded")
            return True
        return False

    def _pause(self, session, reason):
        session.update(state="paused", terminal_reason=None, pause_reason=reason,
                       paused_ts=time.time())
        session.setdefault("history", []).append({"event": "paused", "reason": reason, "at": _now()})
        for step in session["steps"]:
            if step["status"] == "completed":
                continue
            step.setdefault("history", []).append({"event": "paused", "at": _now(),
                "status": step["status"], "owner": step.get("owner"),
                "claim_token": step.get("claim_token"), "lease_expires_at": step.get("lease_expires_at")})
            step["claim_token"] = uuid.uuid4().hex
            step["lease_expires_at"] = None
            step["next_action"] = "stop"

    def pause_session(self, session_id, reason=""):
        if not isinstance(reason, str) or len(reason) > 2000:
            raise HandoffError("reason 必须是最多 2000 字符的文本")
        with self._lock:
            session = self._load(session_id)
            self._require_active(session)
            self._pause(session, reason)
            self._save(session)
            return {"session_id": session_id, "state": "paused", "pause_reason": reason}

    def resume_session(self, session_id, inputs=None, policy=None):
        if inputs is not None and (not isinstance(inputs, dict) or any(not isinstance(v, dict) for v in inputs.values())):
            raise HandoffError("inputs 必须是按 step_id 索引的 payload 补充对象")
        with self._lock:
            session = self._load(session_id)
            if session["state"] not in ("paused", "failed"):
                raise InvalidStepStateError("只有暂停或失败的会话可以恢复")
            for step_id in inputs or {}:
                if self._find_step(session, step_id)["status"] == "completed":
                    raise HandoffError("不能修改已完成步骤的输入")
            updated_policy = normalize_policy({**session["policy"], **(policy or {})})
            # Pause time does not consume the wall-clock budget. Failed budgets require an explicit increase.
            if session.get("paused_ts"):
                session["started_ts"] += time.time() - session["paused_ts"]
            if session["tokens_used"] > updated_policy["max_tokens_budget"] or (time.time() - session["started_ts"]) * 1000 > updated_policy["max_wall_time_ms"]:
                raise HandoffError("预算已耗尽，请通过 policy 显式增加对应预算")
            session.setdefault("history", []).append({"event": "resumed", "at": _now(),
                "previous_reason": session.get("terminal_reason") or session.get("pause_reason"),
                "inputs": inputs or {}, "policy": policy or {}})
            session.update(state="running", terminal_reason=None, policy=updated_policy)
            session.pop("paused_ts", None)
            session.pop("pause_reason", None)
            for step in session["steps"]:
                if step["status"] == "completed":
                    continue
                step["input"].setdefault("payload", {}).update((inputs or {}).get(step["id"], {}))
                step.setdefault("history", []).append({"event": "resumed", "at": _now(),
                    "status": step["status"], "owner": step.get("owner"), "claim_token": step.get("claim_token")})
                step.update(claim_token=uuid.uuid4().hex, lease_expires_at=None, next_action="continue", updated_at=_now())
                if step["status"] != "delegated":
                    step.update(status="pending", owner=step.get("assigned_owner"))
                    if session.get("execution_mode") == "parallel":
                        step["claim_token"] = None
            first = self._next_actionable_step(session) if session.get("execution_mode") != "parallel" else None
            self._save(session)
            return {"session_id": session_id, "state": "running",
                    "next_step": self._envelope(session, first) if first else None,
                    "progress": progress_summary(session["steps"])}

    def _delegate(self, session: dict[str, Any], step: dict[str, Any], feedback: str) -> dict[str, Any]:
        """对同一未完步骤发起一次（或下一轮）小模型委派。"""
        policy = session["policy"]
        if step["attempt"] >= policy["max_attempts"]:
            self._terminate(session, "max_attempts_reached")
            return self._envelope(session, step)
        if self._check_budget(session):
            return self._envelope(session, step)

        step["attempt"] += 1
        if feedback:
            step["input"]["feedback"] = feedback
        scoped = scoped_input(step)
        step["progress_message"] = "备选模型调用中；等待返回后审阅"
        step["updated_at"] = _now()
        self._save(session)
        try:
            result = self.adapter.run(
                scoped,
                attempt=step["attempt"],
                feedback=feedback,
                expected_output=step["input"].get("expected_output"),
                text_detection=policy["text_detection"],
            )
        except BackupModelError as exc:
            from .adapters import BackupResult

            result = BackupResult(ok=False, error=str(exc), model="unavailable", elapsed_ms=0)

        step["elapsed_ms"] = result.elapsed_ms
        session["tokens_used"] += result.token_count
        backup_usage = step.setdefault("backup_usage", {})
        backup_usage["model"] = result.model
        backup_usage["source"] = "mock" if result.model == "mock-backup" else "model_api"
        backup_usage["elapsed_ms"] = backup_usage.get("elapsed_ms", 0) + result.elapsed_ms
        backup_usage["calls"] = backup_usage.get("calls", 0) + 1
        if result.usage_reported:
            for key, value in (("input_tokens", result.prompt_tokens), ("output_tokens", result.completion_tokens)):
                backup_usage[key] = backup_usage.get(key, 0) + value
            backup_usage["reported_calls"] = backup_usage.get("reported_calls", 0) + 1
        step["progress_message"] = "备选结果待审阅" if result.ok else "备选模型未完成"
        step["updated_at"] = _now()
        if step.get("lease_seconds"):
            step["lease_expires_at"] = time.time() + step["lease_seconds"]

        if result.ok:
            session["backup_failures"] = 0
            step["status"] = "delegated"
            step["actor"] = "backup"
            step["output"] = {
                "content": result.content,
                "format": step["input"].get("expected_output", {}).get("type", "text"),
                "artifacts": [],
            }
            step["next_action"] = "continue"
            step["attempts"].append(
                {
                    "n": step["attempt"],
                    "actor": "backup",
                    "status": "completed",
                    "at": _now(),
                }
            )
        else:
            session["backup_failures"] += 1
            step["actor"] = "backup"
            step["output"] = None
            step["attempts"].append(
                {
                    "n": step["attempt"],
                    "actor": "backup",
                    "status": "failed",
                    "error": result.error,
                    "at": _now(),
                }
            )
            if result.refusal is not None and policy["stop_on_backup_refusal"]:
                self._terminate(session, "backup_refused")
            elif session["backup_failures"] >= policy["max_backup_failures"]:
                self._terminate(session, "backup_unavailable")
            else:
                # 回到主模型；下一轮 report_primary_result 会再次委派同一步
                step["status"] = "awaiting_primary"
                step["next_action"] = "retry_delegate"
                step["refusal"] = {
                    "detected": True,
                    "verdict": "inability",
                    "reason": result.error or "备选模型未能完成本步",
                    "evidence": "",
                    "matcher": "backup_failure",
                }
        return self._envelope(session, step)

    # ---------- 对外工具方法 ----------

    def start_session(
        self,
        task: str,
        steps: list[dict[str, Any]],
        policy: dict[str, Any] | None = None,
        session_id: str | None = None,
        execution_mode: str = "sequential",
        *,
        knowledge: dict | None = None,
    ) -> dict[str, Any]:
        if not isinstance(task, str) or not task.strip():
            raise HandoffError("task 必须是非空字符串")
        normalized_steps = validate_steps(steps)
        normalized_policy = normalize_policy(policy)
        if execution_mode not in ("sequential", "parallel"):
            raise HandoffError("execution_mode 只能为 sequential 或 parallel")
        if (execution_mode == "parallel" or (knowledge or {}).get("template")) and "max_wall_time_ms" not in (policy or {}):
            normalized_policy["max_wall_time_ms"] = 4 * 60 * 60 * 1000
        session_id = session_id or uuid.uuid4().hex[:12]
        if self._path(session_id).exists():
            raise HandoffError(f"会话 id 已存在: {session_id}")

        session: dict[str, Any] = {
            "session_id": session_id,
            **({"knowledge": knowledge} if knowledge is not None else {}),
            "task": task,
            "execution_mode": execution_mode,
            "policy": normalized_policy,
            "state": "running",
            "terminal_reason": None,
            "created_at": _now(),
            "updated_at": _now(),
            "started_ts": time.time(),
            "tokens_used": 0,
            "backup_failures": 0,
            "steps": [],
        }
        for index, step in enumerate(normalized_steps):
            session["steps"].append(
                {
                    **step,
                    "index": index,
                    "status": "pending",
                    "actor": "none",
                    "attempt": 0,
                    "output": None,
                    "refusal": None,
                    "next_action": "continue",
                    "elapsed_ms": None,
                    "attempts": [],
                    "progress_percent": 0,
                    "progress_message": None,
                    "updated_at": _now(),
                    "usage": {},
                    "assigned_owner": step.get("owner"),
                }
            )
        with self._lock:
            if self._path(session_id).exists():
                raise HandoffError(f"会话 id 已存在: {session_id}")
            first = self._next_actionable_step(session) if execution_mode == "sequential" else None
            self._save(session)
            return {
                "session_id": session_id,
                **({"knowledge": knowledge} if knowledge is not None else {}),
                "policy": normalized_policy,
                "next_step": self._envelope(session, first) if first else None,
                "progress": progress_summary(session["steps"]),
            }

    def get_next_step(self, session_id: str) -> dict[str, Any]:
        with self._lock:
            session = self._load(session_id)
            step = self._next_actionable_step(session) if session["state"] == "running" and session.get("execution_mode") != "parallel" else None
            if step is not None:
                self._save(session)
            return {
                "session_id": session_id,
                "step": self._envelope(session, step) if step else None,
                "progress": progress_summary(session["steps"]),
            }

    def report_primary_result(
        self,
        session_id: str,
        step_id: str,
        result: Any,
        *,
        status: str | None = None,
        reason: str | None = None,
        error: dict[str, Any] | None = None,
        agent_id: str | None = None,
        claim_token: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            session = self._load(session_id)
            self._require_active(session)
            step = self._find_step(session, step_id)
            self._check_owner(step, agent_id, claim_token)
            if step["status"] != "awaiting_primary":
                raise InvalidStepStateError(
                    f"步骤 {step_id} 当前状态为 {step['status']}，只能对 awaiting_primary 步骤提交结果"
                )
            if self._check_budget(session):
                self._save(session)
                return self._envelope(session, step)

            decision = classify(
                result,
                status=status,
                reason=reason,
                error=error,
                expected_output=step["input"].get("expected_output"),
                text_detection=session["policy"]["text_detection"],
            )
            step["attempts"].append(
                {
                    "n": step["attempt"],
                    "actor": "primary",
                    "verdict": decision.verdict,
                    "matcher": decision.matcher,
                    "at": _now(),
                }
            )
            step["refusal"] = decision.as_dict() if not decision.verdict == VERDICT_COMPLETED else None

            if decision.verdict == VERDICT_COMPLETED:
                step["progress_percent"] = 100
                step["updated_at"] = _now()
                step["status"] = "completed"
                step["actor"] = "primary"
                step["output"] = _normalize_output(
                    result, step["input"].get("expected_output")
                )
                step["next_action"] = "continue"
                self._maybe_complete_session(session)
            elif session.get("knowledge", {}).get("template"):
                step["actor"] = "primary"
                self._pause(session, reason or "step_blocked")
            else:
                step["actor"] = "primary"
                self._delegate(session, step, feedback="")

            self._save(session)
            return self._envelope(session, step)

    def delegate_step(
        self,
        session_id: str,
        step_id: str,
        *,
        reason: str = "",
        feedback: str = "",
        agent_id: str | None = None,
        claim_token: str | None = None,
    ) -> dict[str, Any]:
        """主动委派：跳过主模型尝试与拒绝判定，直接把当前步骤交给小模型。"""
        with self._lock:
            session = self._load(session_id)
            self._require_active(session)
            step = self._find_step(session, step_id)
            self._check_owner(step, agent_id, claim_token)
            if step["status"] == "pending":
                if session.get("execution_mode") == "parallel":
                    raise InvalidStepStateError("parallel 会话必须先 claim_next_step")
                done = {s["id"] for s in session["steps"] if s["status"] == "completed"}
                if not set(step["input"].get("depends_on", [])).issubset(done):
                    raise InvalidStepStateError("前序步骤尚未完成")
                step["status"] = "awaiting_primary"
                step["next_action"] = "continue"
            elif step["status"] != "awaiting_primary":
                raise InvalidStepStateError(
                    f"步骤 {step_id} 当前状态为 {step['status']}，"
                    "只能主动委派 pending 或 awaiting_primary 步骤"
                )
            note = reason[:200]
            combined = "；".join(p for p in (note, feedback[:500]) if p)
            if combined:
                step["input"]["feedback"] = combined
            step["attempts"].append(
                {
                    "n": step["attempt"],
                    "actor": "primary",
                    "verdict": "proactive",
                    "reason": note,
                    "at": _now(),
                }
            )
            self._delegate(session, step, feedback=combined)
            self._save(session)
            return self._envelope(session, step)

    def review_handoff(
        self,
        session_id: str,
        step_id: str,
        decision: str,
        feedback: str = "",
        agent_id: str | None = None,
        claim_token: str | None = None,
    ) -> dict[str, Any]:
        if decision not in ("accept", "retry"):
            raise HandoffError("decision 只能是 accept 或 retry")
        with self._lock:
            session = self._load(session_id)
            self._require_active(session)
            step = self._find_step(session, step_id)
            self._check_owner(step, agent_id, claim_token)
            if step["status"] != "delegated":
                raise InvalidStepStateError(
                    f"步骤 {step_id} 当前状态为 {step['status']}，只有 delegated 步骤可审阅"
                )
            step["attempts"].append(
                {"n": step["attempt"], "actor": "primary_review", "decision": decision, "at": _now()}
            )
            if decision == "accept":
                step["progress_percent"] = 100
                step["updated_at"] = _now()
                step["status"] = "completed"
                step["next_action"] = "continue"
                self._maybe_complete_session(session)
            else:
                # 主模型再次拒绝：对同一步发起下一轮委派
                self._delegate(session, step, feedback=feedback)
            self._save(session)
            return self._envelope(session, step)

    def get_step(self, session_id: str, step_id: str) -> dict[str, Any]:
        with self._lock:
            session = self._load(session_id)
            return self._envelope(session, self._find_step(session, step_id))

    @staticmethod
    def _check_owner(step: dict[str, Any], agent_id: str | None, claim_token: str | None = None) -> None:
        if step.get("owner") and step["owner"] != agent_id:
            raise InvalidStepStateError("agent_id 必须与步骤 owner 一致")
        if (step.get("claim_token") or claim_token) and step.get("claim_token") != claim_token:
            raise InvalidStepStateError("claim_token 已失效，请使用最新认领返回的 token")
        if step["status"] == "awaiting_primary" and step.get("lease_expires_at") and time.time() >= step["lease_expires_at"]:
            raise InvalidStepStateError("任务租约已到期，请先重新认领")

    @staticmethod
    def _paths_conflict(a: dict[str, Any], b: dict[str, Any]) -> bool:
        def paths(step):
            return [os.path.normcase(os.path.abspath(p)).replace("\\", "/").rstrip("/")
                    for p in step["input"].get("constraints", {}).get("write_paths", [])]
        return any(x == y or x.startswith(y + "/") or y.startswith(x + "/")
                   for x in paths(a) for y in paths(b))

    def claim_next_step(self, session_id: str, agent_id: str, *, role: str = "",
                        model: str = "", lease_seconds: int = 900) -> dict[str, Any]:
        """Claim with process-safe serialization and a renewable lease."""
        if not isinstance(agent_id, str) or not agent_id.strip() or len(agent_id) > 120:
            raise HandoffError("agent_id 必须为 1–120 字符")
        if type(lease_seconds) is not int or not 30 <= lease_seconds <= 3600:
            raise HandoffError("lease_seconds 必须为 30–3600 的整数")
        if not isinstance(role, str) or not isinstance(model, str) or len(role) > 120 or len(model) > 120:
            raise HandoffError("role / model 必须是不超过 120 字符的字符串")
        with self._lock:
            session = self._load(session_id)
            self._require_active(session)
            if session.get("execution_mode") != "parallel":
                raise HandoffError("请在 execution_mode=parallel 的会话中认领任务")
            selected = None
            changed = False
            if not self._check_budget(session):
                now = time.time()
                # Expiry releases work ownership, not the identity of an assigned role.
                for item in session["steps"]:
                    if (item.get("lease_expires_at") or now + 1) <= now and item["status"] == "awaiting_primary":
                        item.setdefault("history", []).append({"event": "lease_expired", "at": _now(),
                            "owner": item.get("owner"), "claim_token": item.get("claim_token")})
                        item.update(status="pending", owner=item.get("assigned_owner"), lease_expires_at=None)
                        item["updated_at"] = _now()
                        changed = True
                done = {s["id"] for s in session["steps"] if s["status"] == "completed"}
                active = [s for s in session["steps"] if s["status"] in ("awaiting_primary", "delegated")]
                for item in session["steps"]:
                    if item["status"] != "pending" or (item.get("owner") and item["owner"] != agent_id):
                        continue
                    if item.get("role") and item["role"] != role:
                        continue
                    if not set(item["input"].get("depends_on", [])).issubset(done):
                        continue
                    if any(self._paths_conflict(item, other) for other in active):
                        continue
                    item.update(owner=agent_id, role=role or item.get("role"),
                                model=model or item.get("model"), status="awaiting_primary",
                                claim_token=uuid.uuid4().hex,
                                lease_expires_at=now + lease_seconds, lease_seconds=lease_seconds,
                                updated_at=_now(), started_at=item.get("started_at") or _now())
                    item.setdefault("history", []).append({"event": "claimed", "at": _now(),
                        "owner": agent_id, "claim_token": item["claim_token"]})
                    selected = item
                    changed = True
                    break
            if changed or session["state"] != "running":
                self._save(session)
            return {"session_id": session_id,
                    "step": self._envelope(session, selected) if selected else None,
                    "progress": progress_summary(session["steps"])}

    def update_step_progress(self, session_id: str, step_id: str, agent_id: str,
                             progress_percent: int | None = None, message: str | None = None,
                             model: str | None = None, input_tokens: int | None = None,
                             output_tokens: int | None = None, cost: float | None = None,
                             currency: str | None = None, claim_token: str | None = None) -> dict[str, Any]:
        for name, value in (("progress_percent", progress_percent), ("input_tokens", input_tokens),
                            ("output_tokens", output_tokens)):
            if value is not None and (type(value) is not int or value < 0):
                raise HandoffError(f"{name} 必须是非负整数")
        if progress_percent is not None and progress_percent > 99:
            raise HandoffError("运行中进度只能为 0–99；提交成功结果后为 100")
        if cost is not None and (type(cost) not in (int, float) or not math.isfinite(cost) or cost < 0):
            raise HandoffError("cost 必须是非负有限数")
        for name, value, limit in (("message", message, 500), ("model", model, 120), ("currency", currency, 8)):
            if value is not None and (not isinstance(value, str) or not value.strip() or len(value) > limit):
                raise HandoffError(f"{name} 必须为 1–{limit} 字符")
        if currency is not None and not re.fullmatch(r"[A-Z]{3,8}", currency):
            raise HandoffError("currency 必须是 3–8 位大写字母币种代码，例如 USD / CNY")
        with self._lock:
            session = self._load(session_id)
            self._require_active(session)
            step = self._find_step(session, step_id)
            if not step.get("owner"):
                raise InvalidStepStateError("请先认领步骤")
            self._check_owner(step, agent_id, claim_token)
            if step["status"] not in ("awaiting_primary", "delegated"):
                raise InvalidStepStateError("此步骤不接受进度更新")
            usage = dict(step.get("usage", {}))
            if cost is not None and not (currency or usage.get("currency")):
                raise HandoffError("上报 cost 时必须指定 currency")
            if currency and usage.get("currency") and currency != usage["currency"]:
                raise HandoffError("同一步骤的费用币种不能变更")
            for key, value in (("input_tokens", input_tokens), ("output_tokens", output_tokens), ("cost", cost)):
                if value is not None:
                    if value < usage.get(key, 0):
                        raise HandoffError(f"{key} 为累计值，不能减少")
                    if key in ("input_tokens", "output_tokens"):
                        session["tokens_used"] += value - usage.get(key, 0)
                    usage[key] = value
            if currency is not None:
                usage["currency"] = currency
            if usage:
                usage["source"] = "agent_reported"
            step["usage"] = usage
            for key, value in (("progress_percent", progress_percent), ("progress_message", message), ("model", model)):
                if value is not None:
                    step[key] = value
            step["updated_at"] = _now()
            step["lease_expires_at"] = time.time() + step.get("lease_seconds", 900)
            self._check_budget(session)
            self._save(session)
            return self._envelope(session, step)

    def list_sessions(self) -> dict[str, Any]:
        """Dashboard projection: never return payloads, output or refusal evidence."""
        sessions = []
        unreadable = 0
        for path in self.state_dir.glob("*.json"):
            try:
                session = self._load(path.stem)
                steps = session["steps"]
                progress = progress_summary(steps)
                for info, step in zip(progress, steps):
                    info["goal"] = step["goal"]
                    info["depends_on"] = step["input"].get("depends_on", [])
                    info["write_paths"] = step["input"].get("constraints", {}).get("write_paths", [])
                    info["lease_expires_at"] = step.get("lease_expires_at")
                    info["backup_usage"] = step.get("backup_usage", {})
                    info["attempt"] = step.get("attempt", 0)
                    info["started_at"] = step.get("started_at")
                    info["analysis_artifacts"] = step.get("analysis_artifacts", [])
                    artifacts = (step.get("output") or {}).get("artifacts", [])
                    references = [ref for ref in artifacts
                                  if isinstance(ref, str) and SNAPSHOT_ARTIFACT_RE.fullmatch(ref)]
                    if references:
                        info["knowledge_artifacts"] = references
                sessions.append({"session_id": session["session_id"], "task": session["task"],
                                 **({"knowledge": session["knowledge"]} if "knowledge" in session else {}),
                                 "state": session["state"], "execution_mode": session.get("execution_mode", "sequential"),
                                 "pause_reason": session.get("pause_reason"),
                                 "created_at": session["created_at"], "updated_at": session["updated_at"],
                                 "terminal_reason": session["terminal_reason"], "steps": progress})
            except (ValueError, KeyError, TypeError):
                unreadable += 1
        return {"sessions": sorted(sessions, key=lambda s: s["updated_at"], reverse=True),
                "unreadable_sessions": unreadable, "generated_at": _now()}

    def session_status(self, session_id: str) -> dict[str, Any]:
        with self._lock:
            session = self._load(session_id)
            return {
                "session_id": session_id,
                "state": session["state"],
                "pause_reason": session.get("pause_reason"),
                "history": session.get("history", []),
                **({"knowledge": session["knowledge"]} if "knowledge" in session else {}),
                "terminal_reason": session["terminal_reason"],
                "policy": session["policy"],
                "execution_mode": session.get("execution_mode", "sequential"),
                "progress": progress_summary(session["steps"]),
            }

    def abort_session(self, session_id: str, reason: str = "") -> dict[str, Any]:
        with self._lock:
            session = self._load(session_id)
            self._terminate(session, "user_abort")
            session["abort_reason"] = reason[:200]
            self._save(session)
            return {
                "session_id": session_id,
                "state": session["state"],
                "terminal_reason": session["terminal_reason"],
            }
