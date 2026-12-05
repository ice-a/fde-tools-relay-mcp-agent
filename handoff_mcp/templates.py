"""Task inputs and acceptance criteria for the three built-in workflows."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .contracts import TEMPLATE_NAMES


@dataclass(frozen=True)
class Stage:
    id: str
    role: str
    goal: str
    acceptance: str
    fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class Template:
    title: str
    group: str
    stages: tuple[Stage, ...]

    @property
    def fields(self) -> list[str]:
        return sorted({field for stage in self.stages for field in stage.fields})


RECALL = Stage("recall", "research", "查阅所选知识组中与任务有关的资料",
               "用 search_knowledge 检索问题，按需阅读原文，交付相关快照的 artifact 或记录无匹配。")
TEMPLATES = {
    "software-development": Template("软件开发", "软件开发", (
        Stage("implement", "implementation", "在指定工作目录实现改动",
              "用 manage_worktree 按需创建独立工作目录，用 capture_code_diff 记录基线、实际差异和证据引用。",
              ("repository", "base_commit", "worktree")),
        Stage("verify", "verification", "验证当前改动并归档测试结果",
              "用 run_tests 执行命令参数数组，交付实际退出码、日志证据和回归条件。",
              ("worktree", "test_command")),
    )),
    "web-analysis": Template("爬虫与 Web 分析", "Web 分析", (
        Stage("compare", "analysis", "比较授权页面的离线响应与解析逻辑",
              "用 import_browser_capture 脱敏归档请求，record_javascript 保存来源版本和参数定位行，引用样本及代码位置。",
              ("samples", "parser", "javascript_version")),
        Stage("verify", "verification", "用离线样本复核解析结果",
              "用 replay_parser 将离线样本传入解析器，比较预期 JSON 和实际输出，交付回归证据。",
              ("samples", "parser", "runtime", "test_command")),
    )),
    "mobile-analysis": Template("移动端分析", "移动端分析", (
        Stage("compare", "analysis", "对照授权应用构建的元数据与观察记录",
              "用 inspect_mobile_sample 建立样本档案，compare_mobile_samples 比较构建，引用 Manifest、DEX 方法或原生库哈希。",
              ("platform", "builds", "samples", "tool_versions")),
        Stage("verify", "verification", "在对应构建上复核差异",
              "用 run_mobile_tool 或 import_mobile_artifact 归档 ADB、JADX、Frida、原生/iOS 产物，记录复核条件和证据位置。",
              ("platform", "builds", "tool_versions", "test_command")),
    )),
}
ARCHIVE = Stage("archive", "documentation", "归档报告与可复用经验",
                "用 import_document 保存 Markdown 报告。可复用结论用 save_memory 引用小节，"
                "项目验证结论附证据。在本步 result.artifacts 中填写固定版本的引用。")


def list_templates() -> dict[str, list]:
    result = []
    for name in TEMPLATE_NAMES:
        template = TEMPLATES[name]
        result.append({"template": name, "title": template.title, "default_group": template.group,
                       "fields": template.fields,
                       "steps": [{"id": stage.id, "role": stage.role, "goal": stage.goal,
                                  "done_when": stage.acceptance} for stage in (RECALL, *template.stages, ARCHIVE)]})
    return {"templates": result}


def knowledge_scope(project: Any, groups: Any, template: str | None = None) -> dict:
    def name(value: Any) -> str:
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > 128 or not value.isprintable():
            raise ValueError("项目和分组需为 1–128 个可显示字符")
        return value.strip()

    if not isinstance(groups, list) or not 1 <= len(groups) <= 32:
        raise ValueError("groups 需含 1–32 个分组")
    cleaned = [name(group) for group in groups]
    if len(set(cleaned)) != len(cleaned):
        raise ValueError("groups 中的分组名称须唯一")
    scope = {"project": name(project), "groups": cleaned}
    if template:
        scope["template"] = template
    return scope


def build_template(name: str, task: str, project: str, groups: list | None, context: dict) -> tuple[list, dict]:
    if not isinstance(name, str) or name not in TEMPLATES:
        raise ValueError("未知模板，可用 list_task_templates 查看")
    template = TEMPLATES[name]
    scope = knowledge_scope(project, [template.group] if groups is None else groups, name)
    if not isinstance(context, dict) or context.keys() - set(template.fields):
        raise ValueError(f"{name} 的 context 字段可选范围为 {', '.join(template.fields)}")
    for key, value in context.items():
        values = value if key in ("samples", "builds") else [value]
        if not isinstance(values, list) or len(values) > 64 or any(
            not isinstance(item, str) or not item.strip() or len(item) > 4096 for item in values
        ):
            raise ValueError(f"context.{key} 的格式无效")
    if "worktree" in context and not Path(context["worktree"]).is_absolute():
        raise ValueError("worktree 需为执行宿主上的绝对目录")

    steps = []
    for stage in (RECALL, *template.stages, ARCHIVE):
        payload = {key: context[key] for key in stage.fields if key in context}
        payload["task"] = task
        step_input = {"goal": stage.goal, "payload": payload,
                      "depends_on": [steps[-1]["id"]] if steps else [],
                      "expected_output": {"type": "text", "done_when": stage.acceptance}}
        if stage.id == "implement" and "worktree" in context:
            step_input["constraints"] = {"write_paths": [context["worktree"]]}
        steps.append({"id": stage.id, "role": stage.role, "goal": stage.goal, "input": step_input})
    return steps, scope
