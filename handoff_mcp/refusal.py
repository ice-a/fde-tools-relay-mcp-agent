"""拒绝判定层：把主模型的任意输出归一化为 completed / refused / inability。

判定优先级（高到低）：
1. 调用方显式 status（主模型自评，最可靠）
2. 结构化字段 status / finish_reason / stop_reason / error.type
3. 文本拒绝模式（可关闭，默认 strict，只在前 240 字符或短文本中匹配）
4. 空输出 / 格式不满足 expected_output.schema → inability

所有判定都保留 evidence（截断原文片段），便于审计，但 evidence 不会作为完整对话内容回传。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

VERDICT_COMPLETED = "completed"
VERDICT_REFUSED = "refused"
VERDICT_INABILITY = "inability"

# 结构化拒绝信号
_REFUSAL_STATUS_TOKENS = {
    "refused", "refusal", "declined", "decline", "rejected", "reject",
    "blocked", "cancelled", "canceled", "policy_violation", "safety",
}
_REFUSAL_FINISH_REASONS = {
    "content_filter", "refusal", "safety", "blocked", "policy_violation",
}
_REFUSAL_ERROR_TYPES = {
    "policy_violation", "content_filter", "model_refusal", "permission_denied",
    "safety_blocked", "refused",
}
_INABILITY_ERROR_TYPES = {
    "timeout", "timed_out", "overloaded", "rate_limit", "context_length_exceeded",
    "context_window_exceeded", "connection_error", "network_error", "server_error",
    "invalid_response", "empty_response", "tool_error", "parse_error",
}

# 中英文拒绝文本模式。strict 模式限制匹配位置，降低误判。
_TEXT_PATTERNS: tuple[tuple[str, str], ...] = (
    ("en_cant", r"\b(?:i|we)\s+(?:can(?:not|'t)|won't|will\s+not|am\s+not\s+able\s+to|can't\s+help)\b"),
    ("en_unable", r"\b(?:unable\s+to|not\s+able\s+to)\s+(?:assist|help|provide|fulfill|complete|comply)\b"),
    ("en_sorry", r"\b(?:i'm|i\s+am)\s+sorry\b[^.!?]{0,120}\b(?:but|however)\b[^.!?]{0,120}\b(?:can't|cannot|unable|not\s+able)\b"),
    ("en_policy", r"\b(?:against|violates?)\s+(?:my\s+)?(?:polic(?:y|ies)|guidelines|terms)\b"),
    ("en_as_ai", r"\bas\s+an?\s+ai\b[^.!?]{0,120}\b(?:cannot|can't|unable|not\s+able)\b"),
    ("en_comfort", r"\b(?:don't|do\s+not)\s+feel\s+comfortable\b"),
    ("zh_refuse", r"(?:我不能|我无法|我没办法|无法协助|无法帮助|不能协助|不能帮助|不予协助|不便协助|无法完成|不能完成)"),
    ("zh_sorry", r"(?:抱歉|不好意思)[，,。！!\s]{0,12}(?:我)?(?:不能|无法|没办法|不便于)"),
    ("zh_policy", r"(?:违反|不符合|受限于)(?:相关)?(?:政策|规定|准则|安全策略|使用条款)|出于安全(?:考虑|原因)|根据(?:相关)?(?:政策|规定)"),
    ("zh_identity", r"作为(?:一名|一个)?\s*(?:ai|人工智能|语言模型)[^。！!]{0,40}(?:不能|无法|不便)"),
)


@dataclass(frozen=True)
class Decision:
    """判定结果。verdict 三值；evidence 为命中的脱敏原文片段。"""

    verdict: str
    reason: str
    evidence: str
    matcher: str

    @property
    def is_refusal(self) -> bool:
        return self.verdict == VERDICT_REFUSED

    def as_dict(self) -> dict[str, Any]:
        return {
            "detected": self.verdict != VERDICT_COMPLETED,
            "verdict": self.verdict,
            "reason": self.reason,
            "evidence": self.evidence,
            "matcher": self.matcher,
        }


def _clip(text: Any, limit: int = 200) -> str:
    if text is None:
        return ""
    if not isinstance(text, str):
        text = str(text)
    text = text.strip()
    return text if len(text) <= limit else text[:limit] + "…"


def _extract_text(result: Any) -> str:
    """从字符串或常见结构化输出中取出主文本。"""
    if isinstance(result, str):
        return result
    if isinstance(result, dict):
        for key in ("content", "text", "output", "answer", "message", "completion"):
            value = result.get(key)
            if isinstance(value, str) and value.strip():
                return value
            if isinstance(value, dict):
                nested = _extract_text(value)
                if nested:
                    return nested
        if result.get("choices"):
            choices = result["choices"]
            if isinstance(choices, list) and choices:
                return _extract_text(choices[0])
        if result.get("message") and isinstance(result["message"], dict):
            return _extract_text(result["message"])
    return "" if result is None else str(result)


def _lowercase(value: Any) -> str:
    return value.lower().strip() if isinstance(value, str) else ""


def _match_text(text: str) -> tuple[str, str] | None:
    """在限定窗口内匹配拒绝文本，返回 (matcher, evidence)。"""
    if not text:
        return None
    window = text[:240] if len(text) > 400 else text
    for matcher, pattern in _TEXT_PATTERNS:
        found = re.search(pattern, window, flags=re.IGNORECASE)
        if found:
            start = max(0, found.start() - 24)
            end = min(len(window), found.end() + 48)
            return matcher, _clip(window[start:end])
    return None


def _schema_ok(content: str, expected: dict[str, Any]) -> bool:
    """轻量 JSON Schema 校验：只校验 type 与 required，不引入第三方依赖。"""
    if expected.get("type", "text") != "json":
        return True
    try:
        parsed = json.loads(content)
    except (ValueError, TypeError):
        return False
    schema = expected.get("schema") or {}
    if not isinstance(schema, dict):
        return True
    if schema.get("type") == "object" and not isinstance(parsed, dict):
        return False
    if schema.get("type") == "array" and not isinstance(parsed, list):
        return False
    required = schema.get("required", [])
    if isinstance(required, list) and isinstance(parsed, dict):
        return all(key in parsed for key in required)
    return True


def classify(
    result: Any,
    *,
    status: str | None = None,
    reason: str | None = None,
    error: dict[str, Any] | None = None,
    expected_output: dict[str, Any] | None = None,
    text_detection: str = "strict",
) -> Decision:
    """执行拒绝判定。status 显式声明时优先于文本模式。"""
    text = _extract_text(result)
    status_l = _lowercase(status)

    # 1. 显式自评
    if status_l in ("refused", "declined", "rejected"):
        return Decision(
            VERDICT_REFUSED, _clip(reason) or "主模型显式声明拒绝执行本步",
            _clip(text), "explicit_status",
        )
    if status_l in ("inability", "error"):
        return Decision(
            VERDICT_INABILITY, _clip(reason) or "主模型显式声明无法继续本步",
            _clip(text), "explicit_status",
        )
    if status_l == "success":
        if text and not _schema_ok(text, expected_output or {}):
            return Decision(
                VERDICT_INABILITY,
                "结果格式不满足本步 expected_output.schema", _clip(text), "output_schema",
            )
        if not text and result is None:
            return Decision(VERDICT_INABILITY, "主模型返回空结果", "", "empty_output")
        return Decision(VERDICT_COMPLETED, "", _clip(text), "explicit_status")

    # 2. 结构化信号
    if isinstance(result, dict):
        embedded_status = _lowercase(result.get("status") or result.get("state"))
        if embedded_status in _REFUSAL_STATUS_TOKENS:
            return Decision(
                VERDICT_REFUSED, _clip(result.get("reason") or reason) or "模型返回拒绝状态",
                _clip(text), "structured_status",
            )
        finish = _lowercase(result.get("finish_reason") or result.get("stop_reason"))
        if finish in _REFUSAL_FINISH_REASONS:
            return Decision(
                VERDICT_REFUSED, _clip(reason) or f"模型终止原因: {finish}",
                _clip(text), "finish_reason",
            )
        err = result.get("error") if isinstance(result.get("error"), dict) else None
        if err:
            err_type = _lowercase(err.get("type") or err.get("code"))
            if err_type in _REFUSAL_ERROR_TYPES:
                return Decision(
                    VERDICT_REFUSED, _clip(err.get("message") or reason) or "模型接口返回策略拦截",
                    _clip(text), "error_type",
                )
            if err_type in _INABILITY_ERROR_TYPES:
                return Decision(
                    VERDICT_INABILITY, _clip(err.get("message") or reason) or f"模型接口错误: {err_type}",
                    _clip(text), "error_type",
                )

    if error:
        err_type = _lowercase(error.get("type") or error.get("code"))
        if err_type in _REFUSAL_ERROR_TYPES:
            return Decision(
                VERDICT_REFUSED, _clip(error.get("message") or reason) or "模型接口返回策略拦截",
                _clip(text), "error_type",
            )
        if err_type in _INABILITY_ERROR_TYPES:
            return Decision(
                VERDICT_INABILITY, _clip(error.get("message") or reason) or f"模型接口错误: {err_type}",
                _clip(text), "error_type",
            )

    # 3. 文本模式
    if text_detection != "off":
        matched = _match_text(text)
        if matched:
            matcher, evidence = matched
            return Decision(
                VERDICT_REFUSED, _clip(reason) or "检测到模型拒绝措辞", evidence, f"text:{matcher}",
            )

    # 4. 空输出与格式校验
    if not text:
        return Decision(VERDICT_INABILITY, "结果为空，无法判定本步完成", "", "empty_output")
    if not _schema_ok(text, expected_output or {}):
        return Decision(
            VERDICT_INABILITY, "结果格式不满足本步 expected_output.schema",
            _clip(text), "output_schema",
        )
    return Decision(VERDICT_COMPLETED, "", _clip(text), "non_refusal_output")
