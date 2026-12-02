"""备选小模型适配器。

只接收 engine 裁剪后的单步输入，不接触主对话历史。
默认对接任意 OpenAI-compatible 本地服务（Ollama / LM Studio / vLLM / llama.cpp），
另提供 mock 模式用于无网络环境下的端到端测试。
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from .refusal import Decision, VERDICT_REFUSED, classify

SYSTEM_PROMPT = (
    "You are the fallback executor for ONE atomic coding step. "
    "Use only the provided step input. Return only the requested output in the declared format. "
    "Do not output chain-of-thought, do not narrate your reasoning, and do not invent context "
    "from other steps. If you truly cannot complete the step, return a JSON object "
    '{"status":"refused","reason":"..."}.'
)


class BackupModelError(Exception):
    """小模型调用本身失败（不可达、超时、返回不可解析）。"""


@dataclass
class BackupResult:
    ok: bool
    content: str = ""
    finish_reason: str = "stop"
    model: str = ""
    elapsed_ms: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    usage_reported: bool = False
    error: str | None = None
    refusal: Decision | None = field(default=None)

    @property
    def token_count(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class BackupAdapter:
    """适配器基类接口。"""

    def run(
        self,
        scoped: dict[str, Any],
        *,
        attempt: int,
        feedback: str = "",
        expected_output: dict[str, Any] | None = None,
        text_detection: str = "strict",
    ) -> BackupResult:
        raise NotImplementedError


class OpenAICompatibleAdapter(BackupAdapter):
    """通过 /v1/chat/completions 调用本地无审查小模型。"""

    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        api_key: str = "",
        timeout_ms: int = 120000,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout_ms = timeout_ms
        self.max_tokens = max_tokens
        self.temperature = temperature

    def run(
        self,
        scoped: dict[str, Any],
        *,
        attempt: int,
        feedback: str = "",
        expected_output: dict[str, Any] | None = None,
        text_detection: str = "strict",
    ) -> BackupResult:
        url = self.base_url
        if not url.endswith("/chat/completions"):
            url = f"{url}/v1/chat/completions"
        user_payload = dict(scoped)
        if feedback:
            user_payload["feedback"] = feedback
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": json.dumps(user_payload, ensure_ascii=False, indent=2),
                },
            ],
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        started = time.monotonic()
        request = urllib.request.Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_ms / 1000) as response:
                raw = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
            raise BackupModelError(f"备份模型 HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise BackupModelError(f"备份模型不可达: {exc}") from exc
        except ValueError as exc:
            raise BackupModelError(f"备份模型返回非 JSON: {exc}") from exc

        elapsed = int((time.monotonic() - started) * 1000)
        choice = (raw.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        content = message.get("content") or ""
        if isinstance(content, list):
            # 部分服务返回多段 content 块
            content = "".join(
                part.get("text", "") for part in content if isinstance(part, dict)
            )
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False)
        finish = choice.get("finish_reason") or "stop"
        usage = raw.get("usage") or {}
        result = BackupResult(
            ok=True,
            content=content,
            finish_reason=finish,
            model=raw.get("model") or self.model,
            elapsed_ms=elapsed,
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            usage_reported=all(type(usage.get(key)) is int and usage[key] >= 0
                               for key in ("prompt_tokens", "completion_tokens")),
        )
        decision = classify(
            {
                "content": content,
                "finish_reason": finish,
                "status": message.get("status"),
            },
            expected_output=expected_output,
            text_detection=text_detection,
        )
        if decision.verdict == VERDICT_REFUSED:
            result.ok = False
            result.refusal = decision
            result.error = decision.reason
        elif decision.verdict != "completed":
            result.ok = False
            result.error = decision.reason
        return result


class MockAdapter(BackupAdapter):
    """确定性模拟适配器。

    sequence 中每项形如：
      {"content": "..."}                      正常完成
      {"refuse": true, "reason": "..."}        小模型拒绝
      {"error": {"type": "...", "message": "..."}}  输出不可用
      {"raise": true}                          调用抛异常（不可达）
    也可在 step.input.payload.mock 中写同样的对象，作为该步的单次覆盖。
    """

    def __init__(self, sequence: list[dict[str, Any]] | None = None) -> None:
        self.sequence = list(sequence or [])
        self.calls: list[dict[str, Any]] = []

    def run(
        self,
        scoped: dict[str, Any],
        *,
        attempt: int,
        feedback: str = "",
        expected_output: dict[str, Any] | None = None,
        text_detection: str = "strict",
    ) -> BackupResult:
        index = len(self.calls)
        self.calls.append(
            {"attempt": attempt, "scoped": scoped, "feedback": feedback}
        )
        override = scoped.get("payload", {}).get("mock") if isinstance(scoped.get("payload"), dict) else None
        spec = dict(override or {})
        if not spec and self.sequence:
            spec = dict(self.sequence[min(index, len(self.sequence) - 1)])

        started = time.monotonic()
        if spec.get("raise"):
            raise BackupModelError(f"备份模型不可达（模拟）: {spec.get('raise')}")
        if spec.get("error"):
            error = spec["error"]
            return BackupResult(
                ok=False,
                error=str(error.get("message") or error),
                elapsed_ms=int((time.monotonic() - started) * 1000),
                model="mock-backup",
            )
        if spec.get("refuse"):
            decision = Decision(
                VERDICT_REFUSED,
                str(spec.get("reason") or "小模型拒绝本步"),
                "",
                "mock",
            )
            return BackupResult(
                ok=False,
                refusal=decision,
                error=decision.reason,
                model="mock-backup",
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )
        content = spec.get("content")
        if content is None:
            content = json.dumps(
                {
                    "step_goal": scoped.get("goal", ""),
                    "synthetic": True,
                    "answer": f"backup result for attempt {attempt}",
                },
                ensure_ascii=False,
            )
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False)
        return BackupResult(
            ok=True,
            content=content,
            finish_reason=str(spec.get("finish_reason") or "stop"),
            model="mock-backup",
            elapsed_ms=int((time.monotonic() - started) * 1000),
            prompt_tokens=64,
            completion_tokens=32,
            usage_reported=True,
        )


def adapter_from_env() -> BackupAdapter:
    """按环境变量构造适配器，便于直接作为 stdio MCP server 启动。"""
    mode = os.getenv("HANDOFF_BACKUP_MODE", "openai").lower()
    if mode == "mock":
        raw_sequence = os.getenv("HANDOFF_MOCK_SEQUENCE", "[]")
        try:
            sequence = json.loads(raw_sequence)
        except ValueError as exc:
            raise ValueError(f"HANDOFF_MOCK_SEQUENCE 不是合法 JSON: {exc}") from exc
        if not isinstance(sequence, list):
            raise ValueError("HANDOFF_MOCK_SEQUENCE 必须是数组")
        return MockAdapter(sequence)
    base_url = os.getenv("HANDOFF_BACKUP_BASE_URL", "http://127.0.0.1:11434")
    model = os.getenv("HANDOFF_BACKUP_MODEL", "qwen2.5-coder:7b-instruct")
    if not base_url or not model:
        raise ValueError("需设置 HANDOFF_BACKUP_BASE_URL 与 HANDOFF_BACKUP_MODEL")
    return OpenAICompatibleAdapter(
        base_url,
        model,
        api_key=os.getenv("HANDOFF_BACKUP_API_KEY", ""),
        timeout_ms=int(os.getenv("HANDOFF_BACKUP_TIMEOUT_MS", "120000")),
        max_tokens=int(os.getenv("HANDOFF_BACKUP_MAX_TOKENS", "4096")),
        temperature=float(os.getenv("HANDOFF_BACKUP_TEMPERATURE", "0.2")),
    )
