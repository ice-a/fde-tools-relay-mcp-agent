"""状态机层：步骤调度、拒绝后委派、回传裁剪、循环与显式终止。

设计约束：
- server 持有唯一权威状态；主模型只提交"本步结果"与"审阅决定"。
- 任何返回给主模型的信封都经过 _envelope 裁剪，只含当前步骤的 input/output/status。
- 委派只在两种事件上触发：主模型拒绝本步、主模型审阅时选择 retry。
"""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .adapters import BackupAdapter, BackupModelError
from .contracts import (
    normalize_policy,
    progress_summary,
    scoped_input,
    validate_steps,
)
from .refusal import VERDICT_COMPLETED, classify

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
            state_dir = Path.home() / ".workbuddy" / "relay-mcp" / "sessions"
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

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
            "step_id": step["id"],
            "index": step["index"],
            "status": step["status"],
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
    ) -> dict[str, Any]:
        if not isinstance(task, str) or not task.strip():
            raise HandoffError("task 必须是非空字符串")
        normalized_steps = validate_steps(steps)
        normalized_policy = normalize_policy(policy)
        session_id = session_id or uuid.uuid4().hex[:12]
        if self._path(session_id).exists():
            raise HandoffError(f"会话 id 已存在: {session_id}")

        session: dict[str, Any] = {
            "session_id": session_id,
            "task": task,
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
                }
            )
        with self._lock:
            first = self._next_actionable_step(session)
            self._save(session)
            return {
                "session_id": session_id,
                "policy": normalized_policy,
                "next_step": self._envelope(session, first) if first else None,
                "progress": progress_summary(session["steps"]),
            }

    def get_next_step(self, session_id: str) -> dict[str, Any]:
        with self._lock:
            session = self._load(session_id)
            step = self._next_actionable_step(session) if session["state"] == "running" else None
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
    ) -> dict[str, Any]:
        with self._lock:
            session = self._load(session_id)
            self._require_active(session)
            step = self._find_step(session, step_id)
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
                step["status"] = "completed"
                step["actor"] = "primary"
                step["output"] = _normalize_output(
                    result, step["input"].get("expected_output")
                )
                step["next_action"] = "continue"
                self._maybe_complete_session(session)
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
    ) -> dict[str, Any]:
        """主动委派：跳过主模型尝试与拒绝判定，直接把当前步骤交给小模型。"""
        with self._lock:
            session = self._load(session_id)
            self._require_active(session)
            step = self._find_step(session, step_id)
            if step["status"] == "pending":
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
    ) -> dict[str, Any]:
        if decision not in ("accept", "retry"):
            raise HandoffError("decision 只能是 accept 或 retry")
        with self._lock:
            session = self._load(session_id)
            self._require_active(session)
            step = self._find_step(session, step_id)
            if step["status"] != "delegated":
                raise InvalidStepStateError(
                    f"步骤 {step_id} 当前状态为 {step['status']}，只有 delegated 步骤可审阅"
                )
            step["attempts"].append(
                {"n": step["attempt"], "actor": "primary_review", "decision": decision, "at": _now()}
            )
            if decision == "accept":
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

    def session_status(self, session_id: str) -> dict[str, Any]:
        with self._lock:
            session = self._load(session_id)
            return {
                "session_id": session_id,
                "state": session["state"],
                "terminal_reason": session["terminal_reason"],
                "policy": session["policy"],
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
